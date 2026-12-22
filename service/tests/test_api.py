from __future__ import annotations

import hashlib
import re
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.api.exceptions import custom_exception_handler
from engage.events.models import CalendarFeedToken, ContextEvent, Event, Registration
from engage.events.services import (
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    revealed_checkin_pin,
    rotate_calendar_feed_token,
)
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import ROLE_PREFIX, _digest
from engage.organizations.models import (
    ContextOrganization,
    Membership,
    Organization,
    Term,
)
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
    session = SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session.save()
    session_key = session.session_key or ""
    session_digest = _digest(session_key)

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
        roles = [f"{ROLE_PREFIX}Instructor"] if user.is_staff else [f"{ROLE_PREFIX}Learner"]
        grant = LaunchGrant.objects.create(
            user=user,
            session_key=session_digest,
            registration=registration,
            deployment=deployment,
            context=context,
            resource_link_id="res-1",
            recognized_roles=roles,
            expires_at=timezone.now() + timedelta(hours=8),
            elevated_role_expires_at=(
                (timezone.now() + timedelta(hours=8)) if user.is_staff else None
            ),
        )
    else:
        grant.session_key = session_digest
        if context:
            grant.context = context
        grant.save()

    cookie_name = settings.SESSION_COOKIE_NAME
    return {"HTTP_COOKIE": f"{cookie_name}={session_key}"}


@pytest.mark.django_db
def test_session_auth_me_and_contexts(
    client: Any, learner_user: User, lti_infra: tuple[LaunchGrant, LTIContext]
) -> None:
    grant, context = lti_infra

    # 1. Unauthenticated request rejected
    res = client.get("/api/v1/auth/me/")
    assert res.status_code == 403

    # 2. Authenticated with session & grant
    headers = auth_header_for_user(learner_user, grant=grant, context=context)
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 200
    data = res.json()
    assert data["id"] == str(learner_user.pk)
    assert data["email"] == "learner@example.edu"
    assert data["context_id"] == str(context.pk)
    assert len(data["contexts"]) == 1
    assert data["contexts"][0]["id"] == str(context.pk)
    assert data["contexts"][0]["title"] == "Intro to Robotics"

    # 3. Revoked grant is omitted from contexts list
    grant.revoked_at = timezone.now()
    grant.save(update_fields=["revoked_at"])
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 200
    assert len(res.json()["contexts"]) == 0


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
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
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
    res = api_client.post(f"/api/v1/organizations/{org.pk}/leave/", **learner_headers)
    assert res.status_code == 400
    assert "Cannot leave as the last active officer" in str(res.json())

    # 2. Officers cannot demote officers, not even themselves -> only campus staff can
    res = api_client.post(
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
    officer_appoint_res = api_client.post(
        f"/api/v1/organizations/{org.pk}/appoint-officer/",
        {"user_id": str(second_learner.pk), "officer_title": "Vice President"},
        format="json",
        **learner_headers,
    )
    assert officer_appoint_res.status_code == 403
    appoint_res = api_client.post(
        f"/api/v1/organizations/{org.pk}/appoint-officer/",
        {"user_id": str(second_learner.pk), "officer_title": "Vice President"},
        format="json",
        **staff_headers,
    )
    assert appoint_res.status_code == 200

    # 4. Now with two officers, learner_user can leave
    res = api_client.post(f"/api/v1/organizations/{org.pk}/leave/", **learner_headers)
    assert res.status_code == 200
    assert res.json()["state"] == "left"

    # 5. Staff can remove the last remaining officer
    staff_remove_res = api_client.post(
        f"/api/v1/memberships/{m_second.pk}/remove-officer/",
        **staff_headers,
    )
    assert staff_remove_res.status_code == 200
    assert staff_remove_res.json()["role"] == "member"


@pytest.mark.django_db
def test_event_rsvp_capacity_hard_cap_and_checkin(
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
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
    res1 = api_client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner1_headers)
    assert res1.status_code == 200
    assert res1.json()["status"] == "registered"

    # 2. Learner 2 tries to RSVP -> fails due to capacity hard-cap
    res2 = api_client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner2_headers)
    assert res2.status_code == 400
    assert "This event is full" in str(res2.json())

    # 3. Learner 1 cancels RSVP -> succeeds
    cancel_res = api_client.post(f"/api/v1/events/{event.pk}/cancel-rsvp/", **learner1_headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    # 4. Now Learner 2 can RSVP
    res2_again = api_client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner2_headers)
    assert res2_again.status_code == 200
    assert res2_again.json()["status"] == "registered"

    # 5. PIN self-check-in with wrong PIN -> fails
    bad_pin_res = api_client.post(
        f"/api/v1/events/{event.pk}/self-check-in/",
        {"pin": "0000"},
        format="json",
        **learner2_headers,
    )
    assert bad_pin_res.status_code == 400
    assert "Invalid check-in PIN" in str(bad_pin_res.json())

    # 6. PIN self-check-in with correct PIN -> succeeds
    good_pin_res = api_client.post(
        f"/api/v1/events/{event.pk}/self-check-in/",
        {"pin": revealed_checkin_pin(event)},
        format="json",
        **learner2_headers,
    )
    assert good_pin_res.status_code == 200
    assert good_pin_res.json()["checked_in_at"] is not None

    # 7. Officer check-in for Learner 1 (who re-registers or is checked in by officer)
    # Register learner 1 again now that capacity can allow or officer checks in
    event.capacity = 5
    event.save(update_fields=["capacity"])
    api_client.post(f"/api/v1/events/{event.pk}/rsvp/", **learner1_headers)

    officer_checkin = api_client.post(
        f"/api/v1/events/{event.pk}/check-in/",
        {"user_id": str(learner_user.pk)},
        format="json",
        **staff_headers,
    )
    assert officer_checkin.status_code == 200
    assert officer_checkin.json()["checked_in_at"] is not None

    # 8. Check my involvement endpoint
    involvement_res = api_client.get("/api/v1/me/involvement/", **learner2_headers)
    assert involvement_res.status_code == 200
    inv_data = involvement_res.json()
    assert len(inv_data["registrations"]) >= 1
    assert len(inv_data["attendances"]) >= 1


@pytest.mark.django_db
def test_openapi_schema_generation(client: Any, staff_user: User) -> None:
    headers = auth_header_for_user(staff_user)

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
def test_session_auth_grant_user_mismatch_rejected(
    client: Any,
    learner_user: User,
    second_learner: User,
    lti_infra: tuple[LaunchGrant, LTIContext],
) -> None:
    grant, context = lti_infra
    # Grant belongs to learner_user, but request is authenticated as second_learner
    headers = auth_header_for_user(second_learner)
    res = client.get("/api/v1/auth/me/", **headers)
    assert res.status_code == 200
    assert len(res.json()["contexts"]) == 0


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
def test_course_space_roster_is_visible_only_to_managers(
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
) -> None:
    """Course, group and program spaces list their roster for managers only.

    Clubs keep the public roster for members (covered by the FERPA test above).
    """
    space = Organization.objects.create(
        slug="space-roster",
        name="Intro to CS",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
        membership_policy=Organization.MembershipPolicy.CLOSED,
    )
    Membership.objects.create(
        organization=space,
        user=learner_user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    Membership.objects.create(
        organization=space,
        user=second_learner,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Teaching assistant",
    )
    outsider = User.objects.create_user(email="outsider@example.edu", display_name="Outsider")
    url = f"/api/v1/organizations/{space.pk}/members/"

    # A member (learner) is refused: the roster is not theirs to read.
    res = api_client.get(url, **auth_header_for_user(learner_user))
    assert res.status_code == 403

    # The officer and campus staff both read the roster.
    officer_res = api_client.get(url, **auth_header_for_user(second_learner))
    assert officer_res.status_code == 200
    assert len(officer_res.json()) == 2

    staff_res = api_client.get(url, **auth_header_for_user(staff_user))
    assert staff_res.status_code == 200
    assert len(staff_res.json()) == 2

    # A non-member cannot see an unlisted space at all.
    unlisted_res = api_client.get(url, **auth_header_for_user(outsider))
    assert unlisted_res.status_code == 404

    # A listed course space is visible to everyone, but its roster is still manager-only.
    space.visibility = Organization.Visibility.LISTED
    space.save(update_fields=["visibility"])
    listed_res = api_client.get(url, **auth_header_for_user(outsider))
    assert listed_res.status_code == 403
    assert "Outsider" not in listed_res.content.decode()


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
    learner_headers = auth_header_for_user(learner_user, grant=grant, context=context)

    res_org = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/",
        {"context": str(context.pk)},
        **learner_headers,
    )
    assert res_org.status_code == 403

    res_evt = client.post(
        f"/api/v1/events/{event.pk}/associate-context/",
        {"context": str(context.pk)},
        **learner_headers,
    )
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
    instructor_headers = auth_header_for_user(instructor, grant=instructor_grant, context=context)

    res_org_ok = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/",
        {"context": str(context.pk)},
        **instructor_headers,
    )
    assert res_org_ok.status_code == 200
    assert res_org_ok.json()["context_id"] == str(context.pk)

    res_evt_ok = client.post(
        f"/api/v1/events/{event.pk}/associate-context/",
        {"context": str(context.pk)},
        **instructor_headers,
    )
    assert res_evt_ok.status_code == 200
    assert res_evt_ok.json()["context_id"] == str(context.pk)


@pytest.mark.django_db
def test_associate_context_with_query_param(
    client: Any, staff_user: User, lti_infra: tuple[LaunchGrant, LTIContext]
) -> None:
    grant, context = lti_infra
    now = timezone.now()
    org = create_organization(staff_user, slug="query-assoc-org", name="Query Assoc Org")
    event = create_event(
        staff_user,
        org,
        title="Query Assoc Event",
        category=Event.Category.MEETING,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=2),
    )
    publish_event(staff_user, event)

    instructor = User.objects.create_user(
        email="instructor-query@campus.edu", display_name="Professor Query"
    )
    instructor_grant = LaunchGrant.objects.create(
        user=instructor,
        session_key="browser-session-instructor-query",
        registration=grant.registration,
        deployment=grant.deployment,
        context=context,
        resource_link_id="res-link-query-1",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=now + timedelta(hours=8),
        elevated_role_expires_at=now + timedelta(hours=8),
    )
    headers = auth_header_for_user(instructor, grant=instructor_grant, context=context)

    # Prior to association, catalog filtered by ?context= does not list the organization
    catalog_res = client.get(f"/api/v1/organizations/?context={context.pk}", **headers)
    assert catalog_res.status_code == 200
    org_ids = [item["id"] for item in catalog_res.json()["results"]]
    assert str(org.pk) not in org_ids

    # Passing context via query param (?context=...) must not 404 even though org
    # is not yet in context.
    res_org = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/?context={context.pk}",
        **headers,
    )
    assert res_org.status_code == 200
    assert res_org.json()["context_id"] == str(context.pk)

    # After association, the organization appears in the context-filtered catalog
    catalog_res_after = client.get(f"/api/v1/organizations/?context={context.pk}", **headers)
    assert catalog_res_after.status_code == 200
    org_ids_after = [item["id"] for item in catalog_res_after.json()["results"]]
    assert str(org.pk) in org_ids_after

    res_evt = client.post(
        f"/api/v1/events/{event.pk}/associate-context/?context={context.pk}",
        **headers,
    )
    assert res_evt.status_code == 200
    assert res_evt.json()["context_id"] == str(context.pk)

    # Passing a non-dict JSON payload with ?context=... returns 400 ValidationError, not 500
    res_list_body = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/?context={context.pk}",
        data=[],
        content_type="application/json",
        **headers,
    )
    assert res_list_body.status_code == 400

    # Passing non-dict JSON payload without query param must return 400 ValidationError, not 500
    res_list_no_param = client.post(
        f"/api/v1/organizations/{org.pk}/associate-context/",
        data=[],
        content_type="application/json",
        **headers,
    )
    assert res_list_no_param.status_code == 400


@pytest.mark.django_db
def test_session_auth_csrf_enforcement_and_bootstrap(staff_user: User, learner_user: User) -> None:
    org = create_organization(
        staff_user,
        slug="csrf-robotics",
        name="CSRF Robotics Society",
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    headers = auth_header_for_user(learner_user)
    session_key = headers["HTTP_COOKIE"].split("=")[1]
    csrf_client = APIClient(enforce_csrf_checks=True)
    csrf_client.cookies[settings.SESSION_COOKIE_NAME] = session_key

    # 1. Unsafe POST without CSRF token is rejected with 403 Forbidden
    rejected = csrf_client.post(f"/api/v1/organizations/{org.pk}/join/")
    assert rejected.status_code == 403
    assert "CSRF" in str(rejected.content)

    # 2. GET /api/v1/auth/me/ sets the CSRF cookie via ensure_csrf_cookie
    me_res = csrf_client.get("/api/v1/auth/me/")
    assert me_res.status_code == 200
    assert settings.CSRF_COOKIE_NAME in csrf_client.cookies
    csrf_token = csrf_client.cookies[settings.CSRF_COOKIE_NAME].value

    # 3. Unsafe POST with invalid CSRF token is rejected with 403 Forbidden
    bad_token_res = csrf_client.post(
        f"/api/v1/organizations/{org.pk}/join/",
        HTTP_X_CSRFTOKEN="invalid-csrf-token-12345",
    )
    assert bad_token_res.status_code == 403
    assert "CSRF" in str(bad_token_res.content)

    # 4. Subsequent POST with valid HTTP_X_CSRFTOKEN succeeds
    join_res = csrf_client.post(
        f"/api/v1/organizations/{org.pk}/join/",
        HTTP_X_CSRFTOKEN=csrf_token,
    )
    assert join_res.status_code == 200
    assert join_res.json()["state"] == "active"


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
    return auth_header_for_user(user, context=context)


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
def test_course_association_exposes_unlisted_org_events_only_to_members(
    client: Any,
    staff_user: User,
    learner_user: User,
    second_learner: User,
    lti_infra: tuple[LaunchGrant, LTIContext],
) -> None:
    _, context = lti_infra
    org = create_organization(
        staff_user,
        slug="secret-lab",
        name="Secret Lab",
        visibility=Organization.Visibility.UNLISTED,
    )
    starts_at = timezone.now() + timedelta(days=7)
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Lab open house",
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=2),
        ),
    )
    ContextEvent.objects.create(context=context, event=event, created_by=staff_user)
    create_membership_for_staff(staff_user, org, learner_user, role=Membership.Role.MEMBER)

    # A non-member in the course neither lists nor fetches the unlisted org's event
    outsider = context_headers_for(second_learner, context)
    res = client.get("/api/v1/events/", **outsider)
    assert res.status_code == 200
    assert str(event.pk) not in [item["id"] for item in res.json()["results"]]
    assert client.get(f"/api/v1/events/{event.pk}/", **outsider).status_code == 404

    # An active member in the course sees it in both places
    insider = context_headers_for(learner_user, context)
    res = client.get("/api/v1/events/", **insider)
    assert str(event.pk) in [item["id"] for item in res.json()["results"]]
    assert client.get(f"/api/v1/events/{event.pk}/", **insider).status_code == 200


@pytest.mark.django_db
def test_context_param_narrows_lists_but_not_detail_lookups(
    client: Any,
    staff_user: User,
    learner_user: User,
    lti_infra: tuple[LaunchGrant, LTIContext],
) -> None:
    """Under a course context, lists keep to its associations while detail opens visible rows.

    The course hero's next event and the recommendation rail link to clubs and events that the
    viewer can see but that no context association points at, so detail must not 404 on one.
    """
    _, context = lti_infra
    club = create_organization(
        staff_user,
        slug="robotics-society",
        name="Robotics Society",
        visibility=Organization.Visibility.LISTED,
    )
    starts_at = timezone.now() + timedelta(days=3)
    lab = publish_event(
        staff_user,
        create_event(
            staff_user,
            club,
            title="Open lab",
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=2),
        ),
    )
    headers = context_headers_for(learner_user, context)

    # Positive control: both rows are visible without the context, so the scoped list is a filter.
    unscoped_orgs = client.get("/api/v1/organizations/", **headers).json()["results"]
    assert str(club.pk) in [item["id"] for item in unscoped_orgs]
    unscoped_events = client.get("/api/v1/events/", **headers).json()["results"]
    assert str(lab.pk) in [item["id"] for item in unscoped_events]

    scoped_orgs = client.get(f"/api/v1/organizations/?context={context.pk}", **headers)
    assert scoped_orgs.status_code == 200
    assert str(club.pk) not in [item["id"] for item in scoped_orgs.json()["results"]]
    scoped_events = client.get(f"/api/v1/events/?context={context.pk}", **headers)
    assert scoped_events.status_code == 200
    assert str(lab.pk) not in [item["id"] for item in scoped_events.json()["results"]]

    club_detail = client.get(f"/api/v1/organizations/{club.slug}/?context={context.pk}", **headers)
    assert club_detail.status_code == 200
    assert club_detail.json()["id"] == str(club.pk)
    event_detail = client.get(f"/api/v1/events/{lab.pk}/?context={context.pk}", **headers)
    assert event_detail.status_code == 200
    assert event_detail.json()["id"] == str(lab.pk)


@pytest.mark.django_db
def test_context_param_never_bypasses_detail_visibility_or_grants(
    client: Any,
    staff_user: User,
    learner_user: User,
    second_learner: User,
    lti_infra: tuple[LaunchGrant, LTIContext],
) -> None:
    """The context param neither exposes an unlisted org or event nor skips the launch grant."""
    _, context = lti_infra
    secret = create_organization(
        staff_user,
        slug="secret-club",
        name="Secret Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    ContextOrganization.objects.create(context=context, organization=secret)
    starts_at = timezone.now() + timedelta(days=7)
    secret_event = publish_event(
        staff_user,
        create_event(
            staff_user,
            secret,
            title="Secret open house",
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=2),
        ),
    )
    ContextEvent.objects.create(context=context, event=secret_event, created_by=staff_user)

    # Associated with the context, yet still hidden from a non-member.
    outsider = context_headers_for(second_learner, context)
    org_url = f"/api/v1/organizations/{secret.pk}/?context={context.pk}"
    event_url = f"/api/v1/events/{secret_event.pk}/?context={context.pk}"
    assert client.get(org_url, **outsider).status_code == 404
    assert client.get(event_url, **outsider).status_code == 404

    create_membership_for_staff(staff_user, secret, learner_user, role=Membership.Role.MEMBER)
    insider = context_headers_for(learner_user, context)
    assert client.get(org_url, **insider).status_code == 200
    assert client.get(event_url, **insider).status_code == 200

    # A context the viewer holds no launch grant for is still refused, as it was before.
    other_context = LTIContext.objects.create(
        deployment=context.deployment,
        context_id="course-202",
        title="Another course",
    )
    assert (
        client.get(
            f"/api/v1/organizations/{secret.pk}/?context={other_context.pk}", **insider
        ).status_code
        == 403
    )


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
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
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

    res = api_client.post(
        f"{base}/approve-membership/",
        {"membership_id": str(to_approve.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "active"

    res = api_client.post(
        f"{base}/decline-membership/",
        {"membership_id": str(to_decline.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "declined"

    res = api_client.post(
        f"{base}/remove-member/", {"user_id": str(applicant.pk)}, format="json", **officer_headers
    )
    assert res.status_code == 200
    assert res.json()["state"] == "removed"

    res = api_client.post(
        f"{base}/restore-membership/",
        {"membership_id": str(to_approve.pk)},
        format="json",
        **officer_headers,
    )
    assert res.status_code == 200
    assert res.json()["state"] == "active"


@pytest.mark.django_db
def test_plain_members_cannot_use_membership_actions(
    api_client: APIClient, staff_user: User, learner_user: User, second_learner: User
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
        res = api_client.post(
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
def test_event_list_shows_checkin_pin_to_managers_without_extra_queries(
    api_client: APIClient,
    staff_user: User,
    learner_user: User,
    django_assert_num_queries: Any,
) -> None:
    org = create_organization(staff_user, slug="list-pin", name="List Pin")
    start = timezone.now() + timedelta(days=1)

    def make_event(title: str) -> Event:
        return publish_event(
            staff_user,
            create_event(
                staff_user,
                org,
                title=title,
                starts_at=start,
                ends_at=start + timedelta(hours=1),
            ),
        )

    event = make_event("Listed")
    manager_headers = auth_header_for_user(staff_user)

    def list_events(headers: dict[str, str]) -> Any:
        res = api_client.get("/api/v1/events/", **headers)
        assert res.status_code == 200
        return res

    rows = {row["id"]: row for row in list_events(manager_headers).json()["results"]}
    assert rows[str(event.pk)]["checkin_pin"] == revealed_checkin_pin(event)
    learner_rows = list_events(auth_header_for_user(learner_user)).json()["results"]
    assert {row["checkin_pin"] for row in learner_rows} == {""}

    with CaptureQueriesContext(connection) as baseline:
        list_events(manager_headers)
    for index in range(3):
        make_event(f"Extra {index}")
    with django_assert_num_queries(len(baseline.captured_queries)):
        list_events(manager_headers)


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
        url,
        {"pin": int(revealed_checkin_pin(event))},
        format="json",
        **auth_header_for_user(learner_user),
    )
    assert numeric.status_code == 200

    fullwidth = "".join(chr(ord(digit) + 0xFEE0) for digit in revealed_checkin_pin(event))
    wrong = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6
    other = User.objects.create_user(email="other@example.edu")
    headers = auth_header_for_user(other)
    refused_non_ascii = api_client.post(url, {"pin": fullwidth}, format="json", **headers)
    refused_wrong = api_client.post(url, {"pin": wrong}, format="json", **headers)
    assert refused_non_ascii.status_code == refused_wrong.status_code == 400
    assert refused_non_ascii.json() == refused_wrong.json()


@pytest.mark.django_db
def test_manager_check_ins_are_not_throttled(api_client: APIClient, staff_user: User) -> None:
    org = create_organization(staff_user, slug="front-desk", name="Front Desk")
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Registration day",
            starts_at=now + timedelta(minutes=10),
            ends_at=now + timedelta(hours=2),
        ),
    )
    headers = auth_header_for_user(staff_user)
    for index in range(12):
        attendee = User.objects.create_user(email=f"walk-up-{index}@example.edu")
        registration = register_for_event(event, attendee)
        res = api_client.post(
            f"/api/v1/events/{event.pk}/check-in/",
            {"registration_id": str(registration.pk)},
            format="json",
            **headers,
        )
        assert res.status_code == 200, res.json()


@pytest.mark.django_db
def test_check_in_pin_guesses_stay_throttled(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    org = create_organization(staff_user, slug="pin-desk", name="Pin Desk")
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
    wrong = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6
    headers = auth_header_for_user(learner_user)
    statuses = [
        api_client.post(
            f"/api/v1/events/{event.pk}/check-in/", {"pin": wrong}, format="json", **headers
        ).status_code
        for _ in range(11)
    ]
    assert statuses == [400] * 10 + [429]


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
    monkeypatch.setattr(
        "engage.notifications.services.queue_email", lambda **kwargs: sent.append(kwargs)
    )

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
    assert officer_view["checkin_pin"] == revealed_checkin_pin(capped)

    cancel_registration(learner_user, registration)
    cancelled = api_client.get(f"/api/v1/events/{capped.pk}/", **learner_headers).json()
    assert cancelled["registration_status"] == "cancelled"
    assert cancelled["is_registered"] is False
    assert cancelled["spots_left"] == 3


@pytest.mark.django_db
def test_schema_access_permissions_staff_anonymous_and_debug(
    client: Any, staff_user: User, learner_user: User
) -> None:
    """Test schema and documentation endpoint protection under DEBUG True/False."""
    staff_headers = auth_header_for_user(staff_user)
    learner_headers = auth_header_for_user(learner_user)

    # 1. Under DEBUG=False (production mode)
    with override_settings(DEBUG=False):
        # Anonymous gets 401 or 403
        anon_res = client.get("/api/v1/schema/")
        assert anon_res.status_code in (401, 403)

        anon_docs = client.get("/api/v1/docs/")
        assert anon_docs.status_code in (401, 403)

        # Authenticated non-staff learner gets 403
        learner_res = client.get("/api/v1/schema/", **learner_headers)
        assert learner_res.status_code == 403

        learner_docs = client.get("/api/v1/docs/", **learner_headers)
        assert learner_docs.status_code == 403

        # Authenticated staff gets 200
        staff_res = client.get("/api/v1/schema/", **staff_headers)
        assert staff_res.status_code == 200

        staff_docs = client.get("/api/v1/docs/", **staff_headers)
        assert staff_docs.status_code == 200

    # 2. Under DEBUG=True (development mode)
    with override_settings(DEBUG=True):
        # Anonymous gets 200
        anon_debug = client.get("/api/v1/schema/")
        assert anon_debug.status_code == 200

        # Learner gets 200
        learner_debug = client.get("/api/v1/schema/", **learner_headers)
        assert learner_debug.status_code == 200


@pytest.mark.django_db
def test_organization_slug_lookup_and_filtering(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Test organization lookup by slug and ?slug= query filter."""
    org1 = create_organization(staff_user, slug="robotics-club", name="Robotics Club")
    create_organization(staff_user, slug="chess-society", name="Chess Society")

    learner_headers = auth_header_for_user(learner_user)

    # Filter by slug
    res1 = api_client.get("/api/v1/organizations/?slug=robotics-club", **learner_headers)
    assert res1.status_code == 200
    data1 = res1.json()
    assert data1["count"] == 1
    assert data1["results"][0]["id"] == str(org1.pk)
    assert data1["results"][0]["slug"] == "robotics-club"

    res2 = api_client.get("/api/v1/organizations/?slug=chess-society", **learner_headers)
    assert res2.status_code == 200
    assert res2.json()["count"] == 1
    assert res2.json()["results"][0]["slug"] == "chess-society"

    res_missing = api_client.get("/api/v1/organizations/?slug=non-existent", **learner_headers)
    assert res_missing.status_code == 200
    assert res_missing.json()["count"] == 0

    # Retrieve by slug
    slug_detail = api_client.get("/api/v1/organizations/robotics-club/", **learner_headers)
    assert slug_detail.status_code == 200
    assert slug_detail.json()["id"] == str(org1.pk)
    assert slug_detail.json()["name"] == "Robotics Club"

    # Retrieve by UUID still works
    uuid_detail = api_client.get(f"/api/v1/organizations/{org1.pk}/", **learner_headers)
    assert uuid_detail.status_code == 200
    assert uuid_detail.json()["slug"] == "robotics-club"

    # Retrieve unknown slug returns 404
    unknown_detail = api_client.get("/api/v1/organizations/unknown-slug/", **learner_headers)
    assert unknown_detail.status_code == 404

    # Detail action (members) by slug
    members_res = api_client.get("/api/v1/organizations/robotics-club/members/", **learner_headers)
    assert members_res.status_code == 200

    # Detail action (join) by slug
    join_res = api_client.post("/api/v1/organizations/robotics-club/join/", **learner_headers)
    assert join_res.status_code == 200
    assert join_res.json()["organization"]["slug"] == "robotics-club"

    # Detail action (leave) by slug
    leave_res = api_client.post("/api/v1/organizations/robotics-club/leave/", **learner_headers)
    assert leave_res.status_code == 200


@pytest.mark.django_db
def test_event_tab_filtering(api_client: APIClient, staff_user: User, learner_user: User) -> None:
    """Test EventViewSet tab filtering (upcoming, past, mine) and ordering preservation."""
    org = create_organization(staff_user, slug="event-tabs-club", name="Event Tabs Club")
    now = timezone.now()

    # Past events
    past_1 = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Past Event 1 (ended 1h ago)",
            starts_at=now - timedelta(hours=3),
            ends_at=now - timedelta(hours=1),
        ),
    )
    past_2 = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Past Event 2 (ended 5h ago)",
            starts_at=now - timedelta(hours=7),
            ends_at=now - timedelta(hours=5),
        ),
    )

    # Upcoming events
    upcoming_soon = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Upcoming Soon (starts in 1h)",
            starts_at=now + timedelta(hours=1),
            ends_at=now + timedelta(hours=2),
        ),
    )
    upcoming_later = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Upcoming Later (starts in 10h)",
            starts_at=now + timedelta(hours=10),
            ends_at=now + timedelta(hours=12),
        ),
    )

    # Register learner for past_1 and upcoming_later
    register_for_event(past_1, learner_user)
    register_for_event(upcoming_later, learner_user)

    learner_headers = auth_header_for_user(learner_user)

    # 1. tab=upcoming: ends_at >= now, ordered by starts_at asc
    upcoming_res = api_client.get("/api/v1/events/?tab=upcoming", **learner_headers)
    assert upcoming_res.status_code == 200
    upcoming_titles = [e["title"] for e in upcoming_res.json()["results"]]
    assert upcoming_titles == [upcoming_soon.title, upcoming_later.title]

    # 2. tab=past: ends_at < now, ordered by ends_at desc
    past_res = api_client.get("/api/v1/events/?tab=past", **learner_headers)
    assert past_res.status_code == 200
    past_titles = [e["title"] for e in past_res.json()["results"]]
    # past_1 ended 1h ago, past_2 ended 5h ago -> past_1 comes first
    assert past_titles == [past_1.title, past_2.title]

    # Preserving explicit ?ordering= on past tab
    past_ordered = api_client.get("/api/v1/events/?tab=past&ordering=ends_at", **learner_headers)
    assert past_ordered.status_code == 200
    past_ordered_titles = [e["title"] for e in past_ordered.json()["results"]]
    assert past_ordered_titles == [past_2.title, past_1.title]

    # 3. tab=mine: registered published events, ordered by starts_at asc
    mine_res = api_client.get("/api/v1/events/?tab=mine", **learner_headers)
    assert mine_res.status_code == 200
    mine_titles = [e["title"] for e in mine_res.json()["results"]]
    assert mine_titles == [past_1.title, upcoming_later.title]


@pytest.mark.django_db
def test_event_list_filters_by_organization_id_or_slug(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """?organization= takes a club id or slug and never lists events of a hidden club."""
    now = timezone.now()
    robotics = create_organization(staff_user, slug="robotics-club", name="Robotics Club")
    chess = create_organization(staff_user, slug="chess-society", name="Chess Society")
    hidden = create_organization(
        staff_user,
        slug="secret-club",
        name="Secret Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    for org, title in ((robotics, "Rover Night"), (chess, "Blitz Night"), (hidden, "Vault Night")):
        publish_event(
            staff_user,
            create_event(
                staff_user,
                org,
                title=title,
                starts_at=now + timedelta(hours=1),
                ends_at=now + timedelta(hours=2),
            ),
        )
    learner_headers = auth_header_for_user(learner_user)

    def titles_for(query: str) -> list[str]:
        res = api_client.get(f"/api/v1/events/?{query}", **learner_headers)
        assert res.status_code == 200, res.content
        return [e["title"] for e in res.json()["results"]]

    assert titles_for(f"organization={robotics.pk}") == ["Rover Night"]
    assert titles_for("organization=robotics-club") == ["Rover Night"]
    assert titles_for("organization=no-such-club") == []
    assert titles_for("organization=secret-club") == []


@pytest.mark.django_db
def test_calendar_feed_token_and_ical_export(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Test calendar token rotation, revocation, invalid tokens, inactive user, and feed content."""
    learner_headers = auth_header_for_user(learner_user)
    org = create_organization(staff_user, slug="cal-org", name="Calendar Club")
    now = timezone.now()

    # Anonymous cannot request a token
    anon_post = api_client.post("/api/v1/me/calendar-token/")
    assert anon_post.status_code in (401, 403)

    # 1. Request token
    token_res1 = api_client.post("/api/v1/me/calendar-token/", **learner_headers)
    assert token_res1.status_code == 200
    token1_data = token_res1.json()
    token1 = token1_data["token"]
    assert token1_data["feed_path"] == f"/api/v1/me/calendar.ics?token={token1}"

    # Verify CalendarFeedToken in database
    db_token1 = CalendarFeedToken.objects.get(user=learner_user, revoked_at__isnull=True)
    assert db_token1.is_active is True

    # 2. Token rotation revokes previous token
    token_res2 = api_client.post("/api/v1/me/calendar-token/", **learner_headers)
    assert token_res2.status_code == 200
    token2 = token_res2.json()["token"]
    assert token2 != token1

    db_token1.refresh_from_db()
    assert db_token1.is_active is False
    assert db_token1.revoked_at is not None

    db_token2 = CalendarFeedToken.objects.get(user=learner_user, revoked_at__isnull=True)
    assert db_token2.is_active is True

    # 3. Feed authentication checks
    # Missing token query param -> 401
    missing_res = api_client.get("/api/v1/me/calendar.ics")
    assert missing_res.status_code == 401

    # Invalid / bogus token -> 401
    invalid_res = api_client.get("/api/v1/me/calendar.ics?token=bogus_token_value")
    assert invalid_res.status_code == 401

    # Revoked token -> 401
    revoked_res = api_client.get(f"/api/v1/me/calendar.ics?token={token1}")
    assert revoked_res.status_code == 401

    # Inactive user -> 401
    learner_user.is_active = False
    learner_user.save()
    inactive_res = api_client.get(f"/api/v1/me/calendar.ics?token={token2}")
    assert inactive_res.status_code == 401

    learner_user.is_active = True
    learner_user.save()

    # 4. Feed content validation
    # Event A: Published, learner registered -> STATUS:CONFIRMED
    event_a = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Confirmed Tech Talk",
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
        ),
    )
    register_for_event(event_a, learner_user)

    # Event B: Published, learner registered, then cancelled -> STATUS:CANCELLED
    event_b = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Cancelled Workshop",
            starts_at=now + timedelta(days=2),
            ends_at=now + timedelta(days=2, hours=2),
        ),
    )
    register_for_event(event_b, learner_user)
    cancel_event(staff_user, event_b)

    # Event C: Published, learner NOT registered -> should not appear
    publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Other Event Not Attending",
            starts_at=now + timedelta(days=3),
            ends_at=now + timedelta(days=3, hours=2),
        ),
    )

    # Event D: Published, learner registered, voluntarily cancelled RSVP, then event cancelled
    event_d = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Voluntarily Cancelled RSVP Event",
            starts_at=now + timedelta(days=4),
            ends_at=now + timedelta(days=4, hours=2),
        ),
    )
    reg_d = register_for_event(event_d, learner_user)
    cancel_registration(learner_user, reg_d)
    cancel_event(staff_user, event_d)

    feed_res = api_client.get(f"/api/v1/me/calendar.ics?token={token2}")
    assert feed_res.status_code == 200
    assert "text/calendar" in feed_res.headers["Content-Type"]
    assert feed_res.headers["Cache-Control"] == "private, no-cache, no-store, must-revalidate"
    content = feed_res.content.decode("utf-8")

    assert "X-WR-CALNAME:Engage Events" in content
    assert "SUMMARY:Confirmed Tech Talk" in content
    assert "STATUS:CONFIRMED" in content
    assert "SUMMARY:Cancelled Workshop" in content
    assert "STATUS:CANCELLED" in content
    assert "SUMMARY:Other Event Not Attending" not in content
    assert "SUMMARY:Voluntarily Cancelled RSVP Event" not in content


@pytest.mark.django_db
def test_spa_catchall_route(client: Any) -> None:
    """Test SPA negative lookahead catch-all route resolution."""
    # Arbitrary client-side routes are served by home_view
    app_res = client.get("/app/dashboard/")
    assert app_res.status_code == 200

    clubs_res = client.get("/explore/clubs/robotics/")
    assert clubs_res.status_code == 200

    arbitrary_res = client.get("/some/deep/spa/route")
    assert arbitrary_res.status_code == 200

    # Events and organizations routes are served by home_view (SPA catchall)
    events_res = client.get("/events/")
    assert events_res.status_code == 200

    event_detail_res = client.get("/events/11111111-2222-3333-4444-555555555555/")
    assert event_detail_res.status_code == 200

    orgs_res = client.get("/organizations/")
    assert orgs_res.status_code == 200

    # Reserved routes do not fall into catchall
    healthz_res = client.get("/healthz")
    assert healthz_res.status_code == 200
    assert healthz_res.json() == {"status": "ok"}
    assert client.get("/healthz/").status_code == 200

    # Root static assets and files with extensions do not fall into catchall
    favicon_res = client.get("/favicon.ico")
    assert favicon_res.status_code == 404

    robots_res = client.get("/robots.txt")
    assert robots_res.status_code == 404

    assert client.get("/missing.svg").status_code == 404
    assert client.get("/some/asset.png").status_code == 404

    # Non-existent API route gives 404 from API router, not 200 SPA view
    api_res = client.get("/api/v1/non-existent-api-route/")
    assert api_res.status_code == 404

    # POST to SPA catch-all route gives 405 Method Not Allowed
    assert client.post("/events/").status_code == 405

    # Home view sets csrf cookie
    assert client.get("/").cookies[settings.CSRF_COOKIE_NAME].value


@pytest.mark.django_db
def test_rotate_calendar_feed_token_service(learner_user: User) -> None:
    """Test domain service rotate_calendar_feed_token and database unique constraints."""
    raw1, token1 = rotate_calendar_feed_token(learner_user)
    assert token1.is_active is True
    assert token1.user == learner_user
    assert token1.revoked_at is None
    expected_hash1 = hashlib.sha256(raw1.encode("utf-8")).hexdigest()
    assert token1.token_hash == expected_hash1

    # Attempting to insert a second active token violates the unique constraint
    with pytest.raises(IntegrityError), transaction.atomic():
        CalendarFeedToken.objects.create(
            user=learner_user,
            token_hash=hashlib.sha256(b"dummy_active_token").hexdigest(),
        )

    # Rotating token revokes the active token and issues a new one
    raw2, token2 = rotate_calendar_feed_token(learner_user)
    assert raw2 != raw1
    assert token2.is_active is True

    token1.refresh_from_db()
    assert token1.is_active is False
    assert token1.revoked_at is not None

    # Verify only one active token remains
    active_tokens = CalendarFeedToken.objects.filter(user=learner_user, revoked_at__isnull=True)
    assert active_tokens.count() == 1
    assert active_tokens.first() == token2


@pytest.mark.django_db
def test_uuid_like_slug_resolution(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Test resolving organizations by UUID-like slug as well as primary key."""
    uuid_slug = str(uuid.uuid4())
    org = create_organization(
        staff_user,
        slug=uuid_slug,
        name="UUID Slug Organization",
        description="Organization with a slug formatted as a UUID",
        visibility=Organization.Visibility.LISTED,
    )
    headers = auth_header_for_user(learner_user)

    # 1. Retrieve by slug that parses as UUID
    res_by_slug = api_client.get(f"/api/v1/organizations/{uuid_slug}/", **headers)
    assert res_by_slug.status_code == 200
    assert res_by_slug.json()["slug"] == uuid_slug
    assert res_by_slug.json()["id"] == str(org.pk)

    # 2. Retrieve by primary key UUID
    res_by_pk = api_client.get(f"/api/v1/organizations/{org.pk}/", **headers)
    assert res_by_pk.status_code == 200
    assert res_by_pk.json()["slug"] == uuid_slug
    assert res_by_pk.json()["id"] == str(org.pk)

    # 3. Retrieve members by UUID-like slug
    res_members = api_client.get(f"/api/v1/organizations/{uuid_slug}/members/", **headers)
    assert res_members.status_code == 200


@pytest.mark.django_db
def test_openapi_schema_parameters(api_client: APIClient, staff_user: User) -> None:
    """Test OpenAPI schema parameters for events, organizations, and calendar endpoints."""
    headers = auth_header_for_user(staff_user)
    schema_res = api_client.get("/api/v1/schema/?format=json", **headers)
    assert schema_res.status_code == 200
    schema = schema_res.json()

    # /api/v1/me/calendar-token/ POST schema
    cal_token_post = schema["paths"]["/api/v1/me/calendar-token/"]["post"]
    assert "requestBody" not in cal_token_post or cal_token_post["requestBody"] is None
    assert "200" in cal_token_post["responses"]

    # /api/v1/me/calendar.ics GET schema
    cal_feed_get = schema["paths"]["/api/v1/me/calendar.ics"]["get"]
    param_names = [p["name"] for p in cal_feed_get.get("parameters", [])]
    assert "token" in param_names
    assert "text/calendar" in cal_feed_get["responses"]["200"]["content"]

    # /api/v1/organizations/ GET parameters include context
    org_params = {
        p["name"]: p for p in schema["paths"]["/api/v1/organizations/"]["get"]["parameters"]
    }
    assert "context" in org_params
    assert org_params["context"]["schema"]["type"] == "string"
    assert org_params["context"]["schema"]["format"] == "uuid"

    # /api/v1/events/ GET parameters include tab and context
    event_params = {p["name"]: p for p in schema["paths"]["/api/v1/events/"]["get"]["parameters"]}
    assert "tab" in event_params
    assert set(event_params["tab"]["schema"]["enum"]) == {"upcoming", "past", "mine"}
    assert "context" in event_params
    assert event_params["context"]["schema"]["type"] == "string"
    assert event_params["context"]["schema"]["format"] == "uuid"


@pytest.mark.django_db
def test_anonymous_requests_are_refused_for_product_data(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Verify anonymous callers get 403 on every product endpoint and signed-in users still read."""
    org = create_organization(
        staff_user,
        slug="unauth-club",
        name="Unauthenticated Club",
        visibility=Organization.Visibility.LISTED,
    )
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Unauthenticated Event",
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
            audience=Event.Audience.CAMPUS,
        ),
    )

    # Formerly AllowAny reads (org list/detail/roster, event list/detail) and the rest.
    product_urls = [
        "/api/v1/organizations/",
        "/api/v1/organizations/unauth-club/",
        "/api/v1/organizations/unauth-club/members/",
        "/api/v1/events/",
        f"/api/v1/events/{event.pk}/",
        "/api/v1/me/involvement/",
        "/api/v1/me/recommendations/",
        "/api/v1/me/preferences/",
        "/api/v1/auth/me/",
    ]
    for url in product_urls:
        assert api_client.get(url).status_code == 403, url
    assert (
        api_client.post(
            "/api/v1/organizations/", {"name": "New Club", "slug": "new-club"}, format="json"
        ).status_code
        == 403
    )

    # Signed-in learners still read the same data.
    learner_headers = auth_header_for_user(learner_user)
    for url in product_urls:
        assert api_client.get(url, **learner_headers).status_code == 200, url

    # Provider discovery stays public so the login page can render.
    assert api_client.get("/auth/providers/").status_code == 200


@pytest.mark.django_db
def test_self_check_in_action_rate_throttled_at_limit(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Verify that self-check-in enforces checkin throttle scope after 10 attempts (ACT-11)."""
    org = create_organization(
        staff_user,
        slug="throttle-org",
        name="Throttle Org",
        visibility=Organization.Visibility.LISTED,
    )
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="Throttle Event",
            starts_at=now + timedelta(minutes=10),
            ends_at=now + timedelta(hours=2),
        ),
    )
    wrong = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6
    headers = auth_header_for_user(learner_user)
    statuses = [
        api_client.post(
            f"/api/v1/events/{event.pk}/self-check-in/", {"pin": wrong}, format="json", **headers
        ).status_code
        for _ in range(11)
    ]
    assert statuses == [400] * 10 + [429]


@pytest.mark.django_db
def test_custom_actions_reject_non_dict_json_payload(
    api_client: APIClient, staff_user: User, learner_user: User
) -> None:
    """Verify custom action endpoints reject non-dict JSON bodies with 400 Bad Request (ACT-12)."""
    org = create_organization(
        staff_user,
        slug="json-guard-org",
        name="JSON Guard Org",
        visibility=Organization.Visibility.LISTED,
    )
    now = timezone.now()
    event = publish_event(
        staff_user,
        create_event(
            staff_user,
            org,
            title="JSON Guard Event",
            starts_at=now + timedelta(minutes=10),
            ends_at=now + timedelta(hours=2),
        ),
    )
    learner_headers = auth_header_for_user(learner_user)
    staff_headers = auth_header_for_user(staff_user)

    endpoints = [
        (f"/api/v1/events/{event.pk}/self-check-in/", learner_headers),
        (f"/api/v1/events/{event.pk}/check-in/", staff_headers),
        (f"/api/v1/events/{event.pk}/rsvp/", learner_headers),
        (f"/api/v1/events/{event.pk}/associate-context/", staff_headers),
        (f"/api/v1/organizations/{org.slug}/associate-context/", staff_headers),
        (f"/api/v1/organizations/{org.slug}/appoint-officer/", staff_headers),
    ]

    for url, headers in endpoints:
        res = api_client.post(url, [1, 2], format="json", **headers)
        assert res.status_code == 400, f"Expected 400 for {url}, got {res.status_code}"
        assert "Expected a JSON object in request body." in str(res.json()), (
            f"Unexpected error for {url}: {res.json()}"
        )


@pytest.mark.django_db
def test_event_calendar_ics_download_and_visibility(
    api_client: APIClient,
    staff_user: User,
    learner_user: User,
    second_learner: User,
) -> None:
    """Verify per-event .ics download enforces event visibility and returns RFC 5545 payload."""
    campus_org = create_organization(
        staff_user,
        slug="ics-campus-club",
        name="ICS Campus Club",
        visibility=Organization.Visibility.LISTED,
    )
    course_space = create_organization(
        staff_user,
        slug="ics-course-space",
        name="ICS Course Space",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
    )
    create_membership_for_staff(staff_user, campus_org, learner_user, role=Membership.Role.MEMBER)
    create_membership_for_staff(staff_user, course_space, learner_user, role=Membership.Role.MEMBER)

    now = timezone.now()
    campus_event = publish_event(
        staff_user,
        create_event(
            staff_user,
            campus_org,
            title="Campus Robotics Expo",
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
            audience=Event.Audience.CAMPUS,
        ),
    )
    draft_event = create_event(
        staff_user,
        campus_org,
        title="Unpublished Draft Meetup",
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=2),
        audience=Event.Audience.CAMPUS,
    )
    members_only_event = publish_event(
        staff_user,
        create_event(
            staff_user,
            campus_org,
            title="Club Members Workshop",
            starts_at=now + timedelta(days=3),
            ends_at=now + timedelta(days=3, hours=2),
            audience=Event.Audience.MEMBER,
        ),
    )
    course_event = publish_event(
        staff_user,
        create_event(
            staff_user,
            course_space,
            title="CS101 Lab Session",
            starts_at=now + timedelta(days=4),
            ends_at=now + timedelta(days=4, hours=2),
            audience=Event.Audience.MEMBER,
        ),
    )

    # Unauthenticated caller gets 403
    anon_res = api_client.get(f"/api/v1/events/{campus_event.pk}/calendar.ics")
    assert anon_res.status_code == 403

    # Authorized viewer receives 200 and valid iCalendar attachment
    member_headers = auth_header_for_user(learner_user)
    res = api_client.get(f"/api/v1/events/{campus_event.pk}/calendar.ics", **member_headers)
    assert res.status_code == 200
    assert res.headers["Content-Type"].startswith("text/calendar")
    expected_disposition = f'attachment; filename="event-{campus_event.pk}.ics"'
    assert res.headers["Content-Disposition"] == expected_disposition
    assert res.headers["Cache-Control"] == "private, no-cache, no-store, must-revalidate"
    body = res.content.decode("utf-8")
    assert "BEGIN:VCALENDAR" in body
    assert f"UID:event-{campus_event.pk}@engage" in body
    assert f"SUMMARY:{campus_event.title}" in body

    # Course member can also download the course-space event .ics
    course_res = api_client.get(f"/api/v1/events/{course_event.pk}/calendar.ics", **member_headers)
    assert course_res.status_code == 200
    assert f"UID:event-{course_event.pk}@engage" in course_res.content.decode("utf-8")

    # Authenticated outsider receives 404 for draft, members-only, and course-space events
    outsider_headers = auth_header_for_user(second_learner)
    for restricted in (draft_event, members_only_event, course_event):
        restricted_res = api_client.get(
            f"/api/v1/events/{restricted.pk}/calendar.ics", **outsider_headers
        )
        assert restricted_res.status_code == 404

    # Explicit Accept: text/calendar header succeeds (not 406 Not Acceptable)
    accept_res = api_client.get(
        f"/api/v1/events/{campus_event.pk}/calendar.ics",
        HTTP_ACCEPT="text/calendar",
        **member_headers,
    )
    assert accept_res.status_code == 200
    assert accept_res.headers["Content-Type"].startswith("text/calendar")
    assert f"SUMMARY:{campus_event.title}" in accept_res.content.decode("utf-8")

    # Non-UUID event primary key returns 404 (not 400)
    non_uuid_res = api_client.get("/api/v1/events/1234/calendar.ics", **member_headers)
    assert non_uuid_res.status_code == 404


def _term_membership_for_query_count(
    staff_user: User, learner_user: User, term: Term, index: int
) -> None:
    """Join the learner to a club whose membership is tied to a term, for query-count tests."""
    org = create_organization(staff_user, slug=f"term-club-{index}", name=f"Term Club {index}")
    membership = create_membership_for_staff(staff_user, org, learner_user)
    Membership.objects.filter(pk=membership.pk).update(term=term)


@pytest.mark.django_db
def test_membership_list_query_count_does_not_grow_with_terms(
    client: Any, django_assert_num_queries: Any, staff_user: User, learner_user: User
) -> None:
    """Each membership's term end is read from the term joined in the same query."""
    today = timezone.localdate()
    term = Term.objects.create(
        name="Query Term", starts_on=today - timedelta(days=5), ends_on=today + timedelta(days=60)
    )
    headers = auth_header_for_user(learner_user)
    for index in range(3):
        _term_membership_for_query_count(staff_user, learner_user, term, index)
    with CaptureQueriesContext(connection) as baseline:
        assert client.get("/api/v1/memberships/", **headers).status_code == 200

    for index in range(3, 10):
        _term_membership_for_query_count(staff_user, learner_user, term, index)
    with django_assert_num_queries(len(baseline.captured_queries)):
        res = client.get("/api/v1/memberships/", **headers)
    assert res.status_code == 200
    assert res.json()["count"] == 10


@pytest.mark.django_db
def test_my_involvement_query_count_does_not_grow_with_terms(
    client: Any, django_assert_num_queries: Any, staff_user: User, learner_user: User
) -> None:
    """The involvement page reads each membership's term end without a query per membership."""
    today = timezone.localdate()
    term = Term.objects.create(
        name="Involvement Term",
        starts_on=today - timedelta(days=5),
        ends_on=today + timedelta(days=60),
    )
    headers = auth_header_for_user(learner_user)
    for index in range(3):
        _term_membership_for_query_count(staff_user, learner_user, term, index)
    with CaptureQueriesContext(connection) as baseline:
        assert client.get("/api/v1/me/involvement/", **headers).status_code == 200

    for index in range(3, 10):
        _term_membership_for_query_count(staff_user, learner_user, term, index)
    with django_assert_num_queries(len(baseline.captured_queries)):
        res = client.get("/api/v1/me/involvement/", **headers)
    assert res.status_code == 200


@pytest.fixture
def large_club(staff_user: User) -> Organization:
    """A club with 200 active members, named Member 000 to Member 199."""
    club = create_organization(staff_user, slug="large-club", name="Large Club")
    people = User.objects.bulk_create(
        User(email=f"person{n:03}@campus.example.edu", display_name=f"Member {n:03}")
        for n in range(200)
    )
    Membership.objects.bulk_create(
        Membership(organization=club, user=person, state=Membership.State.ACTIVE)
        for person in people
    )
    return club


def _roster(client: Any, club: Organization, viewer: User, search: str | None = None) -> Any:
    """Read a club's roster as a viewer, with an optional search."""
    params = {} if search is None else {"search": search}
    return client.get(
        f"/api/v1/organizations/{club.pk}/members/", params, **auth_header_for_user(viewer)
    )


@pytest.mark.django_db
def test_managers_search_the_roster_by_name_or_email_ignoring_case(
    client: Any, staff_user: User, large_club: Organization
) -> None:
    def found(search: str) -> list[str]:
        response = _roster(client, large_club, staff_user, search)
        assert response.status_code == 200
        return [row["user"]["display_name"] for row in response.json()]

    assert found("mEMBER 04") == [f"Member {n:03}" for n in range(40, 50)]
    assert found(" PERSON117@Campus ") == ["Member 117"]
    assert found("nobody") == []
    # One character matches nearly everyone, so it is ignored. LIKE wildcards are plain text.
    assert len(found("7")) == 200
    assert found("%%") == []


@pytest.mark.django_db
def test_a_plain_member_cannot_use_search_to_test_an_email_address(
    client: Any, staff_user: User, learner_user: User, large_club: Organization
) -> None:
    create_membership_for_staff(staff_user, large_club, learner_user)

    in_club = _roster(client, large_club, learner_user, "person117@campus.example.edu")
    not_in_club = _roster(client, large_club, learner_user, "stranger@campus.example.edu")

    assert in_club.status_code == not_in_club.status_code == 200
    assert in_club.json() == not_in_club.json() == []
    by_name = _roster(client, large_club, learner_user, "member 117").json()
    assert [row["display_name"] for row in by_name] == ["Member 117"]


@pytest.mark.django_db
def test_a_roster_search_with_a_nul_character_is_a_bad_request(
    client: Any, staff_user: User, large_club: Organization
) -> None:
    response = _roster(client, large_club, staff_user, "ab\x00")

    assert response.status_code == 400


@pytest.mark.django_db
def test_the_manager_roster_takes_the_same_queries_for_any_club_size(
    client: Any,
    django_assert_num_queries: Any,
    staff_user: User,
    learner_user: User,
    large_club: Organization,
) -> None:
    small_club = create_organization(staff_user, slug="small-club", name="Small Club")
    create_membership_for_staff(staff_user, small_club, learner_user)
    headers = auth_header_for_user(staff_user)

    def roster_size(club: Organization) -> int:
        return len(client.get(f"/api/v1/organizations/{club.pk}/members/", **headers).json())

    with CaptureQueriesContext(connection) as baseline:
        assert roster_size(small_club) == 1
    with django_assert_num_queries(len(baseline.captured_queries)):
        assert roster_size(large_club) == 200
