from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event, Registration
from engage.events.services import (
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.lti.auth import generate_lti_jwt
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import ROLE_PREFIX
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
)


@pytest.fixture
def staff_user(db: None) -> User:
    return User.objects.create_user(
        email="staff@example.edu",
        display_name="Staff Administrator",
        is_staff=True,
    )


@pytest.fixture
def learner_user(db: None) -> User:
    return User.objects.create_user(
        email="learner@example.edu",
        display_name="Learner One",
        is_staff=False,
    )


@pytest.fixture
def second_learner(db: None) -> User:
    return User.objects.create_user(
        email="learner2@example.edu",
        display_name="Learner Two",
        is_staff=False,
    )


@pytest.fixture
def lti_infra(db: None, learner_user: User) -> tuple[LaunchGrant, LTIContext]:
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.example.edu",
        client_id="engage-client-id",
        auth_login_url="https://canvas.example.edu/login",
        auth_token_url="https://canvas.example.edu/token",
        platform_jwks_url="https://canvas.example.edu/jwks",
    )
    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="deployment-alpha",
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="course-101",
        title="Intro to Robotics",
    )
    grant = LaunchGrant.objects.create(
        user=learner_user,
        session_key="browser-session-1",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="link-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=timezone.now() + timedelta(hours=8),
        elevated_role_expires_at=None,
    )
    return grant, context


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


def auth_header_for_user(
    user: User, grant: LaunchGrant | None = None, context: LTIContext | None = None
) -> dict[str, str]:
    if grant is None:
        registration = LTIRegistration.objects.first() or LTIRegistration.objects.create(
            issuer="https://lms.test",
            client_id="test-client",
            auth_login_url="https://lms.test/login",
            auth_token_url="https://lms.test/token",
            platform_jwks_url="https://lms.test/jwks",
        )
        deployment = LTIDeployment.objects.first() or LTIDeployment.objects.create(
            registration=registration, deployment_id="dep-1"
        )
        grant = LaunchGrant.objects.create(
            user=user,
            session_key="session-dummy",
            registration=registration,
            deployment=deployment,
            resource_link_id="res-1",
            recognized_roles=[f"{ROLE_PREFIX}Learner"],
            expires_at=timezone.now() + timedelta(hours=8),
        )
    token = generate_lti_jwt(
        user_id=user.pk,
        launch_grant_id=grant.pk,
        context_id=context.pk if context else None,
    )
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.mark.django_db
def test_bearer_auth_me_and_invalid_tokens(
    client: Any, learner_user: User, lti_infra: tuple[LaunchGrant, LTIContext]
) -> None:
    grant, context = lti_infra
    token = generate_lti_jwt(
        user_id=learner_user.pk,
        launch_grant_id=grant.pk,
        context_id=context.pk,
    )

    # 1. Unauthenticated request rejected
    res = client.get("/api/v1/auth/me/")
    assert res.status_code == 401

    # 2. Valid Bearer token authenticated
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 200
    data = res.json()
    assert data["id"] == str(learner_user.pk)
    assert data["email"] == "learner@example.edu"
    assert data["context_id"] == str(context.pk)

    # 3. Invalid token rejected
    bad_headers = {"HTTP_AUTHORIZATION": "Bearer invalid.token.payload"}
    res = client.get("/api/v1/auth/me/", **bad_headers)
    assert res.status_code == 401

    # 4. Revoked grant rejected
    grant.revoked_at = timezone.now()
    grant.save(update_fields=["revoked_at"])
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 401


@pytest.mark.django_db
def test_organizations_listing_and_filtering_by_category(
    client: Any, staff_user: User, learner_user: User
) -> None:
    headers = auth_header_for_user(learner_user)

    org_eng = create_organization(
        staff_user,
        slug="robotics",
        name="Robotics Society",
        category=Organization.Category.ENGINEERING_TECH,
        tagline="Building the future",
        visibility=Organization.Visibility.LISTED,
    )
    create_organization(
        staff_user,
        slug="film-club",
        name="Film Club",
        category=Organization.Category.ARTS_MEDIA,
        tagline="Cinema lovers",
        visibility=Organization.Visibility.LISTED,
    )

    # List all
    res = client.get("/api/v1/organizations/", **headers)
    assert res.status_code == 200
    data = res.json()
    items = data["results"] if isinstance(data, dict) and "results" in data else data
    slugs = [item["slug"] for item in items]
    assert "robotics" in slugs
    assert "film-club" in slugs

    # Filter by category engineering_tech
    res = client.get(
        f"/api/v1/organizations/?category={Organization.Category.ENGINEERING_TECH}", **headers
    )
    assert res.status_code == 200
    data = res.json()
    results = data["results"] if isinstance(data, dict) and "results" in data else data
    assert len(results) == 1
    assert results[0]["slug"] == "robotics"

    # Search by tagline
    res = client.get("/api/v1/organizations/?search=Cinema", **headers)
    assert res.status_code == 200
    data = res.json()
    results = data["results"] if isinstance(data, dict) and "results" in data else data
    assert len(results) == 1
    assert results[0]["slug"] == "film-club"

    # Retrieve detail
    res = client.get(f"/api/v1/organizations/{org_eng.pk}/", **headers)
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "Robotics Society"
    assert data["is_member"] is False
    assert data["member_count"] == 0

    # Join organization
    join_res = client.post(f"/api/v1/organizations/{org_eng.pk}/join/", **headers)
    assert join_res.status_code == 200
    assert join_res.json()["state"] == "active"

    # Verify membership updated
    res = client.get(f"/api/v1/organizations/{org_eng.pk}/", **headers)
    assert res.json()["is_member"] is True
    assert res.json()["member_count"] == 1


@pytest.mark.django_db
def test_officer_quorum_on_demotion_and_leaving(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="acm",
        name="ACM Student Chapter",
        category=Organization.Category.ENGINEERING_TECH,
    )

    # Make learner_user the sole active officer
    create_membership_for_staff(
        staff_user, org, learner_user, role=Membership.Role.OFFICER, officer_title="President"
    )

    learner_headers = auth_header_for_user(learner_user)
    staff_headers = auth_header_for_user(staff_user)

    # 1. Sole officer tries to leave -> rejected by officer quorum
    res = client.post(f"/api/v1/organizations/{org.pk}/leave/", **learner_headers)
    assert res.status_code == 400
    assert "Cannot leave as the last active officer" in str(res.json())

    # 2. Non-staff officer tries to remove their own officer role -> rejected by quorum
    res = client.post(
        f"/api/v1/organizations/{org.pk}/remove-officer/",
        {"user_id": str(learner_user.pk)},
        format="json",
        **learner_headers,
    )
    assert res.status_code == 400
    assert "Cannot remove the last active officer" in str(res.json())

    # 3. Add second officer
    m_second = create_membership_for_staff(
        staff_user, org, second_learner, role=Membership.Role.MEMBER
    )
    appoint_res = client.post(
        f"/api/v1/organizations/{org.pk}/appoint-officer/",
        {"user_id": str(second_learner.pk), "officer_title": "Vice President"},
        format="json",
        **learner_headers,
    )
    assert appoint_res.status_code == 200

    # 4. Now with two officers, learner_user can demote second officer or leave
    res = client.post(f"/api/v1/organizations/{org.pk}/leave/", **learner_headers)
    assert res.status_code == 200
    assert res.json()["state"] == "left"

    # 5. Staff can remove the last remaining officer
    staff_remove_res = client.post(
        f"/api/v1/memberships/{m_second.pk}/remove-officer/",
        **staff_headers,
    )
    assert staff_remove_res.status_code == 200
    assert staff_remove_res.json()["role"] == "member"


@pytest.mark.django_db
def test_event_rsvp_capacity_hard_cap_and_checkin(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="ai-club",
        name="AI & ML Club",
        category=Organization.Category.ENGINEERING_TECH,
    )
    create_membership_for_staff(staff_user, org, staff_user, role=Membership.Role.OFFICER)

    now = timezone.now()
    event = create_event(
        staff_user,
        org,
        title="Intro to LLMs Workshop",
        category=Event.Category.WORKSHOP,
        starts_at=now + timedelta(minutes=10),
        ends_at=now + timedelta(hours=2),
        capacity=1,
    )
    event = publish_event(staff_user, event)

    learner1_headers = auth_header_for_user(learner_user)
    learner2_headers = auth_header_for_user(second_learner)
    staff_headers = auth_header_for_user(staff_user)

    # 1. Learner 1 RSVPs -> succeeds
    res1 = client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner1_headers)
    assert res1.status_code == 200
    assert res1.json()["status"] == "registered"

    # 2. Learner 2 tries to RSVP -> fails due to capacity hard-cap
    res2 = client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner2_headers)
    assert res2.status_code == 400
    assert "This event is full" in str(res2.json())

    # 3. Learner 1 cancels RSVP -> succeeds
    cancel_res = client.post(f"/api/v1/events/{event.pk}/cancel-rsvp/", **learner1_headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    # 4. Now Learner 2 can RSVP
    res2_again = client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner2_headers)
    assert res2_again.status_code == 200
    assert res2_again.json()["status"] == "registered"

    # 5. PIN self-check-in with wrong PIN -> fails
    bad_pin_res = client.post(
        f"/api/v1/events/{event.pk}/self-check-in/",
        {"pin": "0000"},
        format="json",
        **learner2_headers,
    )
    assert bad_pin_res.status_code == 400
    assert "Invalid check-in PIN" in str(bad_pin_res.json())

    # 6. PIN self-check-in with correct PIN -> succeeds
    good_pin_res = client.post(
        f"/api/v1/events/{event.pk}/self-check-in/",
        {"pin": event.checkin_pin},
        format="json",
        **learner2_headers,
    )
    assert good_pin_res.status_code == 200
    assert good_pin_res.json()["checked_in_at"] is not None

    # 7. Officer check-in for Learner 1 (who re-registers or is checked in by officer)
    # Register learner 1 again now that capacity can allow or officer checks in
    event.capacity = 5
    event.save(update_fields=["capacity"])
    client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner1_headers)

    officer_checkin = client.post(
        f"/api/v1/events/{event.pk}/check-in/",
        {"user_id": str(learner_user.pk)},
        format="json",
        **staff_headers,
    )
    assert officer_checkin.status_code == 200
    assert officer_checkin.json()["checked_in_at"] is not None

    # 8. Check my involvement endpoint
    involvement_res = client.get("/api/v1/me/involvement/", **learner2_headers)
    assert involvement_res.status_code == 200
    inv_data = involvement_res.json()
    assert len(inv_data["registrations"]) >= 1
    assert len(inv_data["attendances"]) >= 1


@pytest.mark.django_db
def test_openapi_schema_generation(client: Any, learner_user: User) -> None:
    headers = auth_header_for_user(learner_user)

    res = client.get("/api/v1/schema/?format=json", **headers)
    assert res.status_code == 200
    schema = res.json()
    assert "openapi" in schema
    assert "paths" in schema
    assert "/api/v1/organizations/" in schema["paths"]
    assert "/api/v1/events/" in schema["paths"]
    assert "/api/v1/auth/me/" in schema["paths"]

    swagger_res = client.get("/api/v1/swagger-ui/", **headers)
    assert swagger_res.status_code == 200


@pytest.mark.django_db
def test_bearer_auth_grant_user_mismatch_rejected(
    client: Any, learner_user: User, second_learner: User, lti_infra: tuple[LaunchGrant, LTIContext]
) -> None:
    grant, context = lti_infra
    # Grant belongs to learner_user, but token claims sub is second_learner
    mismatched_token = generate_lti_jwt(
        user_id=second_learner.pk,
        launch_grant_id=grant.pk,
        context_id=context.pk,
    )
    headers = {"HTTP_AUTHORIZATION": f"Bearer {mismatched_token}"}
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 401


@pytest.mark.django_db
def test_public_member_serializer_ferpa_privacy(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="privacy-club",
        name="Privacy Society",
    )
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    create_membership_for_staff(
        staff_user, org, second_learner, role=Membership.Role.OFFICER, officer_title="President"
    )

    learner_headers = auth_header_for_user(learner_user)
    staff_headers = auth_header_for_user(staff_user)

    # 1. Non-staff member viewing members roster sees public serializer (no email)
    res = client.get(f"/api/v1/organizations/{org.pk}/members/", **learner_headers)
    assert res.status_code == 200
    members = res.json()
    assert len(members) == 2
    for m in members:
        assert "user_id" in m
        assert "display_name" in m
        assert "role" in m
        assert "officer_title" in m
        assert "user" not in m
        assert "email" not in str(m)

    # 2. Campus staff viewing members roster sees full details (including email)
    staff_res = client.get(f"/api/v1/organizations/{org.pk}/members/", **staff_headers)
    assert staff_res.status_code == 200
    staff_members = staff_res.json()
    assert len(staff_members) == 2
    for m in staff_members:
        assert "user" in m
        assert "email" in m["user"]


@pytest.mark.django_db
def test_context_association_api(
    client: Any, staff_user: User, learner_user: User, lti_infra: tuple[LaunchGrant, LTIContext]
) -> None:
    grant, context = lti_infra
    org = create_organization(
        staff_user,
        slug="cs-club",
        name="CS Club",
        visibility=Organization.Visibility.LISTED,
    )
    now = timezone.now()
    event = create_event(
        staff_user,
        org,
        title="Hackathon",
        category=Event.Category.COMPETITION,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=2),
    )
    publish_event(staff_user, event)

    # Learner grant (not elevated) -> 403 Forbidden
    learner_token = generate_lti_jwt(
        user_id=learner_user.pk,
        launch_grant_id=grant.pk,
        context_id=context.pk,
    )
    learner_headers = {"HTTP_AUTHORIZATION": f"Bearer {learner_token}"}

    res_org = client.post(f"/api/v1/organizations/{org.pk}/associate-context/", **learner_headers)
    assert res_org.status_code == 403

    res_evt = client.post(f"/api/v1/events/{event.pk}/associate-context/", **learner_headers)
    assert res_evt.status_code == 403

    # Instructor grant with elevated role -> 200 OK
    instructor = User.objects.create_user(email="instructor@campus.edu", display_name="Professor")
    instructor_grant = LaunchGrant.objects.create(
        user=instructor,
        session_key="browser-session-instructor",
        registration=grant.registration,
        deployment=grant.deployment,
        context=context,
        resource_link_id="res-link-1",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=now + timedelta(hours=8),
        elevated_role_expires_at=now + timedelta(hours=8),
    )
    instructor_token = generate_lti_jwt(
        user_id=instructor.pk,
        launch_grant_id=instructor_grant.pk,
        context_id=context.pk,
    )
    instructor_headers = {"HTTP_AUTHORIZATION": f"Bearer {instructor_token}"}

    res_org_ok = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/", **instructor_headers
    )
    assert res_org_ok.status_code == 200
    assert res_org_ok.json()["context_id"] == str(context.pk)

    res_evt_ok = client.post(f"/api/v1/events/{event.pk}/associate-context/", **instructor_headers)
    assert res_evt_ok.status_code == 200
    assert res_evt_ok.json()["context_id"] == str(context.pk)


@pytest.mark.django_db
def test_event_delete_is_rejected_and_keeps_the_event(
    api_client: APIClient, staff_user: User
) -> None:
    org = create_organization(staff_user, slug="delete-club", name="Delete Club")
    start = timezone.now() + timedelta(days=1)
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Do not delete",
            starts_at=start,
            ends_at=start + timedelta(hours=1),
        ),
    )
    headers = auth_header_for_user(staff_user)

    res = api_client.delete(f"/api/v1/events/{event.pk}/", **headers)

    assert res.status_code == 405
    assert Event.objects.filter(pk=event.pk).exists()


@pytest.mark.django_db
def test_checkin_pin_is_server_generated_and_rotated_by_managers_only(
    api_client: APIClient, staff_user: User, learner_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = create_organization(staff_user, slug="pin-club", name="Pin Club")
    start = timezone.now() + timedelta(days=1)
    staff_headers = auth_header_for_user(staff_user)
    learner_headers = auth_header_for_user(learner_user)

    created = api_client.post(
        "/api/v1/events/",
        {
            "organization": str(org.pk),
            "title": "Pinned",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=1)).isoformat(),
            "checkin_pin": "1234",
        },
        format="json",
        **staff_headers,
    )
    assert created.status_code == 201
    event_id = created.json()["id"]
    pin = created.json()["checkin_pin"]
    assert re.fullmatch(r"\d{6}", pin)
    assert pin != "1234"
    publish_event(staff_user, Event.objects.get(pk=event_id))

    learner_view = api_client.get(f"/api/v1/events/{event_id}/", **learner_headers)
    assert learner_view.json()["checkin_pin"] == ""
    manager_view = api_client.get(f"/api/v1/events/{event_id}/", **staff_headers)
    assert manager_view.json()["checkin_pin"] == pin

    assert (
        api_client.post(f"/api/v1/events/{event_id}/rotate-pin/", **learner_headers).status_code
        == 403
    )
    monkeypatch.setattr("engage.events.services.secrets.randbelow", lambda _bound: 7)
    rotated = api_client.post(f"/api/v1/events/{event_id}/rotate-pin/", **staff_headers)
    assert rotated.status_code == 200
    assert rotated.json()["checkin_pin"] == "000007"


@pytest.mark.django_db
def test_self_check_in_api_accepts_json_numbers_and_refuses_non_ascii_pins(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="walk-in", name="Walk In")
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Open doors",
            starts_at=now + timedelta(minutes=10),
            ends_at=now + timedelta(hours=2),
        ),
    )
    url = f"/api/v1/events/{event.pk}/self-check-in/"
    numeric = api_client.post(
        url, {"pin": int(event.checkin_pin)}, format="json", **auth_header_for_user(learner_user)
    )
    assert numeric.status_code == 200

    fullwidth = "".join(chr(ord(digit) + 0xFEE0) for digit in event.checkin_pin)
    wrong = "1" * 6 if event.checkin_pin != "1" * 6 else "2" * 6
    other = User.objects.create_user(email="other@example.edu")
    headers = auth_header_for_user(other)
    refused_non_ascii = api_client.post(url, {"pin": fullwidth}, format="json", **headers)
    refused_wrong = api_client.post(url, {"pin": wrong}, format="json", **headers)
    assert refused_non_ascii.status_code == refused_wrong.status_code == 400
    assert refused_non_ascii.json() == refused_wrong.json()


@pytest.mark.django_db
def test_event_counts_match_across_list_detail_and_database(
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="fanout-club",
        name="Fanout Club",
        visibility=Organization.Visibility.LISTED,
    )
    for index in range(3):
        member = User.objects.create_user(email=f"member{index}@example.edu")
        create_membership_for_staff(staff_user, org, member, role=Membership.Role.MEMBER)
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Counted",
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=1),
        ),
    )
    register_for_event(event, learner_user)
    register_for_event(event, second_learner)
    headers = auth_header_for_user(learner_user)

    listed = api_client.get("/api/v1/events/", **headers).json()["results"]
    detail = api_client.get(f"/api/v1/events/{event.pk}/", **headers).json()

    assert Registration.objects.filter(event=event, status="registered").count() == 2
    assert [row["active_registrations_count"] for row in listed] == [2]
    assert detail["active_registrations_count"] == 2


def _query_count(api_client: APIClient, url: str, headers: dict[str, str]) -> int:
    with CaptureQueriesContext(connection) as captured:
        res = api_client.get(url, **headers)
    assert res.status_code == 200
    return len(captured.captured_queries)


@pytest.mark.django_db
def test_event_endpoints_issue_a_constant_number_of_queries(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="query-club", name="Query Club")
    now = timezone.now()
    headers = auth_header_for_user(learner_user)

    def add_events(count: int) -> None:
        for index in range(count):
            event = publish_event(
                staff_user,
                create_event(
                    staff_user,
                    org,
                    title=f"Event {index}",
                    starts_at=now + timedelta(days=1, hours=index),
                    ends_at=now + timedelta(days=1, hours=index + 1),
                ),
            )
            if index % 2:
                register_for_event(event, learner_user)

    add_events(3)
    few_events = _query_count(api_client, "/api/v1/events/", headers)
    add_events(10)
    assert _query_count(api_client, "/api/v1/events/", headers) == few_events

    few_registrations = _query_count(api_client, "/api/v1/me/involvement/", headers)
    for event in Event.objects.all()[:5]:
        register_for_event(event, learner_user)
    assert _query_count(api_client, "/api/v1/me/involvement/", headers) == few_registrations


def _event_in(staff: User, org: Organization, title: str, *, publish: bool = True) -> Event:
    start = timezone.now() + timedelta(days=1)
    event = create_event(
        staff,
        org,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=1),
    )
    return publish_event(staff, event) if publish else event


@pytest.mark.django_db
def test_drafts_are_visible_only_to_officers_and_staff(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(
        staff_user, slug="draft-club", name="Draft Club", visibility=Organization.Visibility.LISTED
    )
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    create_membership_for_staff(
        staff_user, org, officer, role=Membership.Role.OFFICER, officer_title="President"
    )
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    draft = _event_in(staff_user, org, "Draft", publish=False)

    officer_headers = auth_header_for_user(officer)
    listed = api_client.get("/api/v1/events/", **officer_headers).json()["results"]
    assert "Draft" in {row["title"] for row in listed}
    assert api_client.get(f"/api/v1/events/{draft.pk}/", **officer_headers).status_code == 200
    learner_headers = auth_header_for_user(learner_user)
    assert api_client.get(f"/api/v1/events/{draft.pk}/", **learner_headers).status_code == 404


@pytest.mark.django_db
def test_officers_publish_and_cancel_drafts_and_published_events(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="lifecycle", name="Lifecycle Club")
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    create_membership_for_staff(
        staff_user, org, officer, role=Membership.Role.OFFICER, officer_title="President"
    )
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    draft = _event_in(staff_user, org, "Lifecycle", publish=False)
    officer_headers = auth_header_for_user(officer)

    published = api_client.post(f"/api/v1/events/{draft.pk}/publish/", **officer_headers)
    assert published.status_code == 200
    assert published.json()["status"] == "published"

    learner_headers = auth_header_for_user(learner_user)
    assert (
        api_client.post(f"/api/v1/events/{draft.pk}/cancel/", **learner_headers).status_code == 403
    )
    cancelled = api_client.post(f"/api/v1/events/{draft.pk}/cancel/", **officer_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    unpublished = _event_in(staff_user, org, "Still draft", publish=False)
    refused = api_client.post(f"/api/v1/events/{unpublished.pk}/cancel/", **officer_headers)
    assert refused.status_code == 400


@pytest.mark.django_db
def test_cancelling_releases_registrations_and_notifies_registrants(
    api_client: APIClient,
    staff_user: User,
    learner_user: User,
    second_learner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = create_organization(staff_user, slug="cancel-club", name="Cancel Club")
    event = _event_in(staff_user, org, "Will cancel")
    register_for_event(event, learner_user)
    register_for_event(event, second_learner)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr("engage.events.services.queue_email", lambda **kwargs: sent.append(kwargs))

    res = api_client.post(f"/api/v1/events/{event.pk}/cancel/", **auth_header_for_user(staff_user))

    assert res.status_code == 200
    assert Registration.objects.filter(event=event, status="registered").count() == 0
    notified = {mail["recipient"] for mail in sent}
    assert notified == {learner_user.email, second_learner.email}


@pytest.mark.django_db
def test_registrants_keep_cancelled_events_and_cancel_rsvp_is_a_no_op(
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(staff_user, slug="kept-club", name="Kept Club")
    event = _event_in(staff_user, org, "Cancelled later")
    register_for_event(event, learner_user)
    cancel_event(staff_user, event)
    learner_headers = auth_header_for_user(learner_user)

    detail = api_client.get(f"/api/v1/events/{event.pk}/", **learner_headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "cancelled"
    outsider_headers = auth_header_for_user(second_learner)
    assert api_client.get(f"/api/v1/events/{event.pk}/", **outsider_headers).status_code == 404
    rsvp_again = api_client.post(f"/api/v1/events/{event.pk}/cancel-rsvp/", **learner_headers)
    assert rsvp_again.status_code == 200
    assert rsvp_again.json()["status"] == "cancelled"


@pytest.mark.django_db
def test_patch_cannot_cancel_an_event_around_its_registrations(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="patch-club", name="Patch Club")
    event = _event_in(staff_user, org, "Stays published")
    register_for_event(event, learner_user)

    res = api_client.patch(
        f"/api/v1/events/{event.pk}/",
        {"status": "cancelled"},
        format="json",
        **auth_header_for_user(staff_user),
    )

    assert res.status_code == 200
    event.refresh_from_db()
    assert event.status == Event.Status.PUBLISHED
    assert Registration.objects.get(event=event, user=learner_user).is_active


@pytest.mark.django_db
def test_managers_void_and_restore_attendance_through_the_api(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="void-club", name="Void Club")
    event = _event_in(staff_user, org, "Checked in")
    registration = register_for_event(event, learner_user)
    check_in_registration(staff_user, registration)
    staff_headers = auth_header_for_user(staff_user)
    learner_headers = auth_header_for_user(learner_user)
    body = {"registration_id": str(registration.pk)}

    refused = api_client.post(
        f"/api/v1/events/{event.pk}/void-attendance/", body, format="json", **learner_headers
    )
    assert refused.status_code == 403

    voided = api_client.post(
        f"/api/v1/events/{event.pk}/void-attendance/", body, format="json", **staff_headers
    )
    assert voided.status_code == 200
    assert voided.json()["is_voided"] is True

    restored = api_client.post(
        f"/api/v1/events/{event.pk}/restore-attendance/", body, format="json", **staff_headers
    )
    assert restored.status_code == 200
    assert restored.json()["is_voided"] is False

    unknown = api_client.post(
        f"/api/v1/events/{event.pk}/void-attendance/",
        {"registration_id": str(uuid.uuid4())},
        format="json",
        **staff_headers,
    )
    assert unknown.status_code == 404


@pytest.mark.django_db
def test_event_payloads_carry_per_viewer_flags(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="flags-club", name="Flags Club")
    officer = User.objects.create_user(email="officer@example.edu", display_name="Officer")
    create_membership_for_staff(
        staff_user, org, officer, role=Membership.Role.OFFICER, officer_title="President"
    )
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    now = timezone.now()

    def make(title: str, capacity: int | None) -> Event:
        return publish_event(
            staff_user,
            create_event(
                staff_user,
                org,
                title=title,
                capacity=capacity,
                starts_at=now + timedelta(days=1),
                ends_at=now + timedelta(days=1, hours=1),
            ),
        )

    capped = make("Capped", 3)
    make("Open", None)
    registration = register_for_event(capped, learner_user)
    learner_headers = auth_header_for_user(learner_user)
    officer_headers = auth_header_for_user(officer)

    rows = {
        row["title"]: row
        for row in api_client.get("/api/v1/events/", **learner_headers).json()["results"]
    }
    assert rows["Capped"]["is_registered"] is True
    assert rows["Capped"]["registration_status"] == "registered"
    assert rows["Capped"]["spots_left"] == 2
    assert rows["Capped"]["can_manage"] is False
    assert rows["Open"]["is_registered"] is False
    assert rows["Open"]["registration_status"] is None
    assert rows["Open"]["spots_left"] is None

    detail = api_client.get(f"/api/v1/events/{capped.pk}/", **learner_headers).json()
    assert detail["is_registered"] is True
    assert detail["spots_left"] == 2
    assert detail["checkin_pin"] == ""
    officer_view = api_client.get(f"/api/v1/events/{capped.pk}/", **officer_headers).json()
    assert officer_view["can_manage"] is True
    assert officer_view["checkin_pin"] == capped.checkin_pin

    cancel_registration(learner_user, registration)
    cancelled = api_client.get(f"/api/v1/events/{capped.pk}/", **learner_headers).json()
    assert cancelled["registration_status"] == "cancelled"
    assert cancelled["is_registered"] is False
    assert cancelled["spots_left"] == 3
