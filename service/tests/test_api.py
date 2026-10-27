from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.db.models import ProtectedError
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.api.exceptions import custom_exception_handler
from engage.events.models import Event
from engage.events.services import create_event, publish_event
from engage.lti.auth import generate_lti_jwt
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import ROLE_PREFIX
from engage.organizations.models import ContextOrganization, Membership, Organization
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
def test_officer_quorum_on_leaving_and_staff_only_officer_changes(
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

    # 2. Officers cannot demote officers, not even themselves -> only campus staff can
    res = client.post(
        f"/api/v1/organizations/{org.pk}/remove-officer/",
        {"user_id": str(learner_user.pk)},
        format="json",
        **learner_headers,
    )
    assert res.status_code == 403

    # 3. Officers cannot appoint officers; staff can
    m_second = create_membership_for_staff(
        staff_user, org, second_learner, role=Membership.Role.MEMBER
    )
    officer_appoint_res = client.post(
        f"/api/v1/organizations/{org.pk}/appoint-officer/",
        {"user_id": str(second_learner.pk), "officer_title": "Vice President"},
        format="json",
        **learner_headers,
    )
    assert officer_appoint_res.status_code == 403
    appoint_res = client.post(
        f"/api/v1/organizations/{org.pk}/appoint-officer/",
        {"user_id": str(second_learner.pk), "officer_title": "Vice President"},
        format="json",
        **staff_headers,
    )
    assert appoint_res.status_code == 200

    # 4. Now with two officers, learner_user can leave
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
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=2),
        capacity=1,
        checkin_pin="4321",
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
        {"pin": "4321"},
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
def test_organization_delete_is_rejected_for_every_user(
    client: Any, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="chess", name="Chess Club")

    for user in (staff_user, learner_user):
        res = client.delete(f"/api/v1/organizations/{org.pk}/", **auth_header_for_user(user))
        assert res.status_code == 405

    org.refresh_from_db()
    assert org.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_archive_requires_campus_staff(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(staff_user, slug="chess", name="Chess Club")
    create_membership_for_staff(
        staff_user, org, second_learner, role=Membership.Role.OFFICER, officer_title="President"
    )
    archive_url = f"/api/v1/organizations/{org.pk}/archive/"

    # Members and officers are refused by the service with 403
    assert client.post(archive_url, **auth_header_for_user(learner_user)).status_code == 403
    assert client.post(archive_url, **auth_header_for_user(second_learner)).status_code == 403
    org.refresh_from_db()
    assert org.status == Organization.Status.ACTIVE

    res = client.post(archive_url, **auth_header_for_user(staff_user))
    assert res.status_code == 200
    org.refresh_from_db()
    assert org.status == Organization.Status.ARCHIVED


def test_protected_delete_maps_to_conflict() -> None:
    response = custom_exception_handler(ProtectedError("still referenced", set()), {})

    assert response is not None
    assert response.status_code == 409


def context_headers_for(user: User, context: LTIContext) -> dict[str, str]:
    grant = LaunchGrant.objects.create(
        user=user,
        session_key=f"session-{user.pk}",
        registration=context.deployment.registration,
        deployment=context.deployment,
        context=context,
        resource_link_id="res-course",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=timezone.now() + timedelta(hours=8),
    )
    token = generate_lti_jwt(user_id=user.pk, launch_grant_id=grant.pk, context_id=context.pk)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.mark.django_db
def test_course_association_exposes_unlisted_org_only_to_members(
    client: Any,
    staff_user: User,
    learner_user: User,
    second_learner: User,
    lti_infra: tuple[LaunchGrant, LTIContext],
) -> None:
    _, context = lti_infra
    org = create_organization(
        staff_user,
        slug="secret-club",
        name="Secret Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    ContextOrganization.objects.create(context=context, organization=org)
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)

    # Non-member in the course cannot see or fetch the unlisted organization
    outsider = context_headers_for(second_learner, context)
    res = client.get("/api/v1/organizations/", **outsider)
    assert res.status_code == 200
    assert str(org.pk) not in [item["id"] for item in res.json()["results"]]
    assert client.get(f"/api/v1/organizations/{org.pk}/", **outsider).status_code == 404

    # Active member in the course sees it
    insider = context_headers_for(learner_user, context)
    res = client.get("/api/v1/organizations/", **insider)
    assert str(org.pk) in [item["id"] for item in res.json()["results"]]
    assert client.get(f"/api/v1/organizations/{org.pk}/", **insider).status_code == 200


@pytest.mark.django_db
def test_member_count_agrees_between_list_and_detail(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="jazz",
        name="Jazz Collective",
        visibility=Organization.Visibility.UNLISTED,
    )
    third = User.objects.create_user(email="third@example.edu", display_name="Third Member")
    pending = User.objects.create_user(email="pending@example.edu", display_name="Pending")
    for member in (learner_user, second_learner, third):
        create_membership_for_staff(staff_user, org, member, role=Membership.Role.MEMBER)
    Membership.objects.create(organization=org, user=pending, state=Membership.State.PENDING)

    headers = auth_header_for_user(learner_user)
    listed = client.get("/api/v1/organizations/", **headers).json()["results"]
    row = next(item for item in listed if item["id"] == str(org.pk))
    detail = client.get(f"/api/v1/organizations/{org.pk}/", **headers).json()

    active = Membership.objects.filter(organization=org, state=Membership.State.ACTIVE).count()
    assert active == 3
    assert row["member_count"] == detail["member_count"] == active


def add_org_for_query_count(staff_user: User, learner_user: User, index: int) -> None:
    org = create_organization(staff_user, slug=f"club-{index}", name=f"Club {index}")
    if index % 2 == 0:
        create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)


@pytest.mark.django_db
def test_organization_list_query_count_does_not_grow_with_orgs(
    client: Any, django_assert_num_queries: Any, staff_user: User, learner_user: User
) -> None:
    headers = auth_header_for_user(learner_user)
    for index in range(3):
        add_org_for_query_count(staff_user, learner_user, index)
    with CaptureQueriesContext(connection) as baseline:
        assert client.get("/api/v1/organizations/", **headers).status_code == 200

    for index in range(3, 10):
        add_org_for_query_count(staff_user, learner_user, index)
    with django_assert_num_queries(len(baseline.captured_queries)):
        res = client.get("/api/v1/organizations/", **headers)
    assert res.status_code == 200
    assert res.json()["count"] == 10


@pytest.mark.django_db
def test_organization_flags_describe_the_caller(
    client: Any, staff_user: User, learner_user: User
) -> None:
    officer_org = create_organization(staff_user, slug="officer-org", name="A Officer Org")
    pending_org = create_organization(
        staff_user,
        slug="pending-org",
        name="B Pending Org",
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )
    create_organization(staff_user, slug="outside-org", name="C Outside Org")
    create_membership_for_staff(
        staff_user, officer_org, learner_user, role=Membership.Role.OFFICER, officer_title="Chair"
    )
    Membership.objects.create(
        organization=pending_org, user=learner_user, state=Membership.State.PENDING
    )

    headers = auth_header_for_user(learner_user)
    listed = {
        item["slug"]: item
        for item in client.get("/api/v1/organizations/", **headers).json()["results"]
    }
    expected = {
        "officer-org": {
            "is_member": True,
            "is_officer": True,
            "can_manage": True,
            "membership_status": "active",
        },
        "pending-org": {
            "is_member": False,
            "is_officer": False,
            "can_manage": False,
            "membership_status": "pending",
        },
        "outside-org": {
            "is_member": False,
            "is_officer": False,
            "can_manage": False,
            "membership_status": None,
        },
    }
    for slug, flags in expected.items():
        assert {key: listed[slug][key] for key in flags} == flags
        detail = client.get(f"/api/v1/organizations/{listed[slug]['id']}/", **headers).json()
        assert {key: detail[key] for key in flags} == flags

    # Campus staff can manage every organization without holding a membership
    staff_listed = client.get("/api/v1/organizations/", **auth_header_for_user(staff_user)).json()
    staff_flags = {item["slug"]: item for item in staff_listed["results"]}
    assert staff_flags["outside-org"]["can_manage"] is True
    assert staff_flags["outside-org"]["is_officer"] is False
    assert staff_flags["outside-org"]["membership_status"] is None


@pytest.mark.django_db
def test_officers_manage_membership_queue_through_api(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="debate",
        name="Debate Society",
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )
    create_membership_for_staff(
        staff_user, org, learner_user, role=Membership.Role.OFFICER, officer_title="Captain"
    )
    applicant = User.objects.create_user(email="applicant@example.edu", display_name="Applicant")
    decliner = User.objects.create_user(email="decliner@example.edu", display_name="Decliner")
    to_approve = Membership.objects.create(
        organization=org, user=applicant, state=Membership.State.PENDING
    )
    to_decline = Membership.objects.create(
        organization=org, user=decliner, state=Membership.State.PENDING
    )
    officer_headers = auth_header_for_user(learner_user)
    base = f"/api/v1/organizations/{org.pk}"

    res = client.post(
        f"{base}/approve-membership/",
        {"membership_id": str(to_approve.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "active"

    res = client.post(
        f"{base}/decline-membership/",
        {"membership_id": str(to_decline.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "declined"

    res = client.post(
        f"{base}/remove-member/", {"user_id": str(applicant.pk)}, format="json", **officer_headers
    )
    assert res.status_code == 200
    assert res.json()["state"] == "removed"

    res = client.post(
        f"{base}/restore-membership/",
        {"membership_id": str(to_approve.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "active"


@pytest.mark.django_db
def test_plain_members_cannot_use_membership_actions(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(staff_user, slug="debate-2", name="Debate Two")
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)
    pending = Membership.objects.create(
        organization=org, user=second_learner, state=Membership.State.PENDING
    )
    third = User.objects.create_user(email="third2@example.edu", display_name="Third")
    active = create_membership_for_staff(staff_user, org, third, role=Membership.Role.MEMBER)
    removed = Membership.objects.create(
        organization=org,
        user=User.objects.create_user(email="gone@example.edu"),
        state=Membership.State.REMOVED,
    )
    headers = auth_header_for_user(learner_user)
    base = f"/api/v1/organizations/{org.pk}"

    for action, target in (
        ("approve-membership", pending),
        ("decline-membership", pending),
        ("remove-member", active),
        ("restore-membership", removed),
    ):
        res = client.post(
            f"{base}/{action}/", {"membership_id": str(target.pk)}, format="json", **headers
        )
        assert res.status_code == 403, action
    pending.refresh_from_db()
    active.refresh_from_db()
    assert pending.state == Membership.State.PENDING
    assert active.state == Membership.State.ACTIVE


@pytest.mark.django_db
def test_pending_queue_is_visible_only_to_managers(
    client: Any, staff_user: User, learner_user: User, second_learner: User
) -> None:
    org = create_organization(
        staff_user,
        slug="film",
        name="Film Society",
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )
    create_membership_for_staff(
        staff_user, org, learner_user, role=Membership.Role.OFFICER, officer_title="Chair"
    )
    create_membership_for_staff(staff_user, org, second_learner, role=Membership.Role.MEMBER)
    applicant = User.objects.create_user(
        email="applicant3@example.edu", display_name="Applicant Three"
    )
    Membership.objects.create(organization=org, user=applicant, state=Membership.State.PENDING)
    url = f"/api/v1/organizations/{org.pk}/members/"

    # Plain member: public active roster only, the status filter is ignored
    res = client.get(f"{url}?status=pending", **auth_header_for_user(second_learner))
    assert res.status_code == 200
    roster = res.json()
    assert {m["user_id"] for m in roster} == {str(learner_user.pk), str(second_learner.pk)}
    assert all("user" not in m for m in roster)

    # Officer and staff: the requested state with full member details
    for headers in (auth_header_for_user(learner_user), auth_header_for_user(staff_user)):
        res = client.get(f"{url}?status=pending", **headers)
        assert res.status_code == 200
        queue = res.json()
        assert [m["user"]["id"] for m in queue] == [str(applicant.pk)]
        assert queue[0]["user"]["email"] == "applicant3@example.edu"
        assert queue[0]["state"] == "pending"

    # Managers without a status parameter still get the active roster
    res = client.get(url, **auth_header_for_user(learner_user))
    assert {m["state"] for m in res.json()} == {"active"}
    assert len(res.json()) == 2
