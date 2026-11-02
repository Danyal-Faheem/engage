"""Tests for LTI 1.3 Deep Linking 2.0 claims, sessions, picker API, and signed response."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import jwt
import pytest
from django.test import Client, override_settings
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage.accounts.models import User
from engage.events.models import Event
from engage.lti.models import (
    DeepLinkSession,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
from engage.lti.services import (
    CORRELATION_COOKIE,
    DEEP_LINKING_REQUEST_MESSAGE,
    DEEP_LINKING_SETTINGS_CLAIM,
    LTI_CONTEXT_CLAIM,
    LTI_CUSTOM_CLAIM,
    LTI_DEPLOYMENT_CLAIM,
    LTI_MESSAGE_TYPE_CLAIM,
    LTI_RESOURCE_LINK_CLAIM,
    LTI_ROLES_CLAIM,
    LTI_TARGET_CLAIM,
    LTI_VERSION_CLAIM,
    RESOURCE_LAUNCH_MESSAGE,
    ROLE_PREFIX,
    LTIValidationError,
    _digest,
    validate_launch_claims,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.organizations.models import ContextOrganization, Organization


@pytest.fixture
def registration(db: Any) -> LTIRegistration:
    return LTIRegistration.objects.create(
        issuer="https://lms.example.test",
        client_id="engage-client",
        auth_login_url="https://lms.example.test/oidc/auth",
        auth_token_url="https://lms.example.test/oauth/token",
        platform_jwks_url="https://lms.example.test/.well-known/jwks.json",
    )


@pytest.fixture
def deployment(registration: LTIRegistration) -> LTIDeployment:
    return LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")


@pytest.fixture
def context(deployment: LTIDeployment) -> LTIContext:
    return LTIContext.objects.create(
        deployment=deployment,
        context_id="course-v1:Uni+CS101+2026",
        title="Computer Science 101",
        label="CS101",
    )


@pytest.fixture
def instructor(db: Any) -> User:
    return User.objects.create_user(
        email="instructor@example.edu",
        display_name="Prof Ada Lovelace",
    )


@pytest.fixture
def learner(db: Any) -> User:
    return User.objects.create_user(
        email="learner@example.edu",
        display_name="Student Jane",
    )


@pytest.fixture
def club(instructor: User) -> Organization:
    return Organization.objects.create(
        slug="robotics-club",
        name="Robotics Club",
        tagline="Building autonomous systems",
        created_by=instructor,
    )


@pytest.fixture
def course_space(instructor: User, context: LTIContext) -> Organization:
    return Organization.objects.create(
        slug="cs101-space",
        name="CS101 Course Space",
        tagline="Official space for CS101",
        kind=Organization.Kind.COURSE_SPACE,
        created_by=instructor,
    )


@pytest.fixture
def club_event(club: Organization, instructor: User) -> Event:
    now = timezone.now()
    return Event.objects.create(
        organization=club,
        creator=instructor,
        title="Intro to Microcontrollers",
        description="Hands-on workshop on embedded hardware",
        status=Event.Status.PUBLISHED,
        audience=Event.Audience.CAMPUS,
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=2),
    )


def _attempt(
    registration: LTIRegistration,
    *,
    state: str = "state-dl",
    nonce: str = "nonce-dl",
    binding: str = "bind-dl",
) -> OIDCLoginAttempt:
    return OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(binding),
        expected_target="http://testserver/lti/launch/",
        expires_at=timezone.now() + timedelta(minutes=5),
    )


def _dl_claims(
    attempt: OIDCLoginAttempt,
    deployment: LTIDeployment,
    *,
    roles: list[str] | None = None,
    return_url: str = "https://lms.example.test/dl/return",
    accept_types: list[str] | None = None,
    doc_targets: list[str] | None = None,
    data: str = "custom-opaque-data",
    accept_multiple: bool = False,
) -> dict[str, Any]:
    now = timezone.now().timestamp()
    if roles is None:
        roles = [f"{ROLE_PREFIX}Instructor"]
    if accept_types is None:
        accept_types = ["ltiResourceLink"]
    if doc_targets is None:
        doc_targets = ["window"]

    return {
        "iss": attempt.registration.issuer,
        "aud": attempt.registration.client_id,
        "sub": "instructor-sub",
        "nonce": "nonce-dl",
        "iat": now - 1,
        "exp": now + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: DEEP_LINKING_REQUEST_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
        LTI_TARGET_CLAIM: attempt.expected_target,
        LTI_ROLES_CLAIM: roles,
        LTI_CONTEXT_CLAIM: {
            "id": "course-v1:Uni+CS101+2026",
            "title": "Computer Science 101",
            "label": "CS101",
        },
        DEEP_LINKING_SETTINGS_CLAIM: {
            "deep_link_return_url": return_url,
            "accept_types": accept_types,
            "accept_presentation_document_targets": doc_targets,
            "data": data,
            "accept_multiple": accept_multiple,
        },
        "name": "Prof Ada",
        "email": "instructor@example.edu",
    }


# ---------------------------------------------------------------------------
# 1. Claims validation tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_valid_deep_linking_claims(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment)
    launch = validate_launch_claims(claims, registration, attempt)

    assert launch.message_type == DEEP_LINKING_REQUEST_MESSAGE
    assert launch.subject == "instructor-sub"
    assert launch.deep_linking is not None
    assert launch.deep_linking["return_url"] == "https://lms.example.test/dl/return"
    assert launch.deep_linking["data"] == "custom-opaque-data"
    assert launch.deep_linking["accept_multiple"] is False


@pytest.mark.django_db
def test_deep_linking_missing_settings(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment)
    del claims[DEEP_LINKING_SETTINGS_CLAIM]

    with pytest.raises(LTIValidationError, match="Missing deep linking settings"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_deep_linking_learner_role_rejected(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, roles=[f"{ROLE_PREFIX}Learner"])

    with pytest.raises(LTIValidationError, match="require instructor or administrator role"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_deep_linking_accept_types_missing_resource_link(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, accept_types=["html", "image"])

    with pytest.raises(LTIValidationError, match="accept_types must include ltiResourceLink"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_deep_linking_doc_targets_missing_window(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, doc_targets=["iframe"])

    with pytest.raises(
        LTIValidationError, match="accept_presentation_document_targets must include window"
    ):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
@override_settings(DEBUG=False, ENGAGE_ALLOW_INSECURE_DEV=False)
def test_deep_linking_insecure_http_return_url_rejected_in_prod(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, return_url="http://lms.example.test/dl/return")

    with pytest.raises(LTIValidationError, match="deep_link_return_url must use HTTPS"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_deep_linking_oversized_data_rejected(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, data="X" * 5000)

    with pytest.raises(LTIValidationError, match="Deep linking data exceeds 4 KB limit"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_resource_link_custom_engage_target(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)
    now = timezone.now().timestamp()
    claims = {
        "iss": attempt.registration.issuer,
        "aud": attempt.registration.client_id,
        "sub": "user-sub",
        "nonce": "nonce-dl",
        "iat": now - 1,
        "exp": now + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
        LTI_TARGET_CLAIM: attempt.expected_target,
        LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
        LTI_RESOURCE_LINK_CLAIM: {"id": "rl-1"},
        LTI_CUSTOM_CLAIM: {
            "engage_target": "org:00000000-0000-0000-0000-000000000001",
            "other": "ignored",
        },
        "name": "Jane Doe",
    }
    launch = validate_launch_claims(claims, registration, attempt)
    assert launch.message_type == RESOURCE_LAUNCH_MESSAGE
    assert launch.engage_target == "org:00000000-0000-0000-0000-000000000001"


# ---------------------------------------------------------------------------
# 2. Launch & Continue Flow Tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_continue_deep_linking_creates_session_and_elevated_grant(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
) -> None:
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)
    dl_settings = {
        "return_url": "https://lms.example.test/dl/return",
        "data": "opaque-session-state",
        "accept_multiple": False,
    }

    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="instructor-sub",
        resource_link_id="",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        display_name="Prof Ada",
        email=instructor.email,
        message_type=DEEP_LINKING_REQUEST_MESSAGE,
        deep_linking=dl_settings,
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    client.cookies[CORRELATION_COOKIE] = correlation
    res = client.get(f"/lti/continue/{token}/")
    assert res.status_code == 302
    assert res["Location"].startswith("/deep-link/")

    session_id = res["Location"].split("/deep-link/")[1].strip("/")
    session = DeepLinkSession.objects.get(pk=session_id)
    assert session.user is not None
    assert session.user.display_name == "Prof Ada"
    assert session.return_url == "https://lms.example.test/dl/return"
    assert session.data == "opaque-session-state"
    assert session.accept_multiple is False
    assert session.context == context
    assert not session.is_consumed
    assert session.is_valid

    # Verify elevated grant was issued
    grant = LaunchGrant.objects.filter(user=session.user, context=context).first()
    assert grant is not None
    assert grant.elevated_role_expires_at is not None
    assert grant.elevated_role_expires_at > timezone.now()


@pytest.mark.django_db
def test_continue_with_engage_target_org(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
    club: Organization,
) -> None:
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)

    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="user-sub",
        resource_link_id="res-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        display_name="Jane Doe",
        email=instructor.email,
        message_type=RESOURCE_LAUNCH_MESSAGE,
        engage_target=f"org:{club.id}",
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    client.cookies[CORRELATION_COOKIE] = correlation
    res = client.get(f"/lti/continue/{token}/")
    assert res.status_code == 302
    assert res["Location"] == f"/c/{context.context_id}/clubs/{club.slug}"


@pytest.mark.django_db
def test_continue_with_engage_target_org_not_found(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
) -> None:
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)

    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="user-sub",
        resource_link_id="res-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        display_name="Jane Doe",
        email=instructor.email,
        message_type=RESOURCE_LAUNCH_MESSAGE,
        engage_target="org:00000000-0000-0000-0000-000000000000",
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    client.cookies[CORRELATION_COOKIE] = correlation
    res = client.get(f"/lti/continue/{token}/")
    assert res.status_code == 302
    assert res["Location"] == f"/c/{context.context_id}/404"


@pytest.mark.django_db
def test_continue_with_engage_target_event(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
    club_event: Event,
) -> None:
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)

    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="user-sub",
        resource_link_id="res-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        display_name="Jane Doe",
        email=instructor.email,
        message_type=RESOURCE_LAUNCH_MESSAGE,
        engage_target=f"event:{club_event.id}",
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    client.cookies[CORRELATION_COOKIE] = correlation
    res = client.get(f"/lti/continue/{token}/")
    assert res.status_code == 302
    assert res["Location"] == f"/c/{context.context_id}/events/{club_event.id}"


# ---------------------------------------------------------------------------
# 3. Picker API Tests (/api/v1/deep-links/{id}/)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deep_link_session_detail_access_control(
    client: Client,
    instructor: User,
    learner: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        data="state-1",
        expires_at=timezone.now() + timedelta(minutes=30),
    )

    # Anonymous -> 403 Forbidden
    res_anon = client.get(f"/api/v1/deep-links/{session.id}/")
    assert res_anon.status_code == 403

    # Other user -> 404 Not Found (no leaking existence)
    client.force_login(learner)
    res_other = client.get(f"/api/v1/deep-links/{session.id}/")
    assert res_other.status_code == 404

    # Owner -> 200 OK
    client.force_login(instructor)
    res_owner = client.get(f"/api/v1/deep-links/{session.id}/")
    assert res_owner.status_code == 200
    data = res_owner.json()
    assert data["id"] == str(session.id)
    assert data["context"]["id"] == str(context.id)
    assert data["context"]["title"] == context.title
    assert data["accept_multiple"] is False

    # Consumed session -> 404
    session.consumed_at = timezone.now()
    session.save(update_fields=["consumed_at"])
    assert client.get(f"/api/v1/deep-links/{session.id}/").status_code == 404

    # Expired session -> 404
    session.consumed_at = None
    session.expires_at = timezone.now() - timedelta(minutes=1)
    session.save(update_fields=["consumed_at", "expires_at"])
    assert client.get(f"/api/v1/deep-links/{session.id}/").status_code == 404


@pytest.mark.django_db
def test_deep_link_candidates_api(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
    course_space: Organization,
    club_event: Event,
) -> None:
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)

    # 1. Query organizations
    res_orgs = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=org")
    assert res_orgs.status_code == 200
    org_results = res_orgs.json()["results"]
    org_ids = [r["id"] for r in org_results]
    assert str(club.id) in org_ids
    assert str(course_space.id) in org_ids

    # Verify labels (kind)
    club_item = next(r for r in org_results if r["id"] == str(club.id))
    assert club_item["kind"] == "club"
    space_item = next(r for r in org_results if r["id"] == str(course_space.id))
    assert space_item["kind"] == "course_space"

    # Search filter
    res_search = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=org&search=Robotics")
    assert res_search.status_code == 200
    search_results = res_search.json()["results"]
    assert len(search_results) == 1
    assert search_results[0]["id"] == str(club.id)

    # 2. Query events
    res_events = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=event")
    assert res_events.status_code == 200
    event_results = res_events.json()["results"]
    assert any(e["id"] == str(club_event.id) for e in event_results)

    # 3. Invalid candidate type -> 400
    res_invalid = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=invalid")
    assert res_invalid.status_code == 400


@pytest.mark.django_db
def test_deep_link_respond_single_use_and_jwt_verification(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
) -> None:
    tool_key = rotate_tool_key()
    assert tool_key is not None

    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        data="opaque-lms-data-123",
        accept_multiple=False,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)

    # Respond with chosen club
    payload = {"items": [{"type": "org", "id": str(club.id)}]}
    res = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        payload,
        content_type="application/json",
    )
    assert res.status_code == 200
    resp_data = res.json()
    assert resp_data["form_action"] == "https://lms.example.test/dl/return"
    assert resp_data["return_url"] == f"/lti/deep-link/{session.id}/return/"
    jwt_token = resp_data["jwt"]

    # Verify session is consumed
    session.refresh_from_db()
    assert session.is_consumed
    assert session.consumed_at is not None

    # Context organization association row created
    assert ContextOrganization.objects.filter(context=context, organization=club).exists()

    # Verify second respond attempt fails (single use)
    res_repeat = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        payload,
        content_type="application/json",
    )
    assert res_repeat.status_code == 404

    # Verify signed JWT against public JWKS
    jwks_res = client.get("/lti/jwks/")
    assert jwks_res.status_code == 200
    jwk = jwks_res.json()["keys"][0]
    public_key = RSAAlgorithm.from_jwk(jwk)

    decoded = jwt.decode(
        jwt_token,
        public_key,
        algorithms=["RS256"],
        audience=registration.issuer,
    )
    assert decoded["iss"] == registration.client_id
    assert decoded["aud"] == registration.issuer
    assert (
        decoded["https://purl.imsglobal.org/spec/lti/claim/deployment_id"]
        == deployment.deployment_id
    )
    assert (
        decoded["https://purl.imsglobal.org/spec/lti/claim/message_type"]
        == "LtiDeepLinkingResponse"
    )
    assert decoded["https://purl.imsglobal.org/spec/lti/claim/version"] == "1.3.0"
    assert decoded["https://purl.imsglobal.org/spec/lti-dl/claim/data"] == "opaque-lms-data-123"

    items = decoded["https://purl.imsglobal.org/spec/lti-dl/claim/content_items"]
    assert len(items) == 1
    assert items[0]["type"] == "ltiResourceLink"
    assert items[0]["title"] == club.name
    assert items[0]["custom"]["engage_target"] == f"org:{club.id}"
    assert items[0]["window"]["targetName"] == "_blank"


@pytest.mark.django_db
def test_deep_link_respond_visibility_revalidated_and_multiple_rejected(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
) -> None:
    rotate_tool_key()
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_multiple=False,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)

    # Multiple items rejected when accept_multiple is False
    multi_payload = {
        "items": [
            {"type": "org", "id": str(club.id)},
            {"type": "org", "id": str(club.id)},
        ]
    }
    res_multi = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        multi_payload,
        content_type="application/json",
    )
    assert res_multi.status_code == 400

    # Archive/hide club -> 403 Forbidden on respond
    club.status = "archived"
    club.save(update_fields=["status"])

    single_payload = {"items": [{"type": "org", "id": str(club.id)}]}
    res_hidden = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        single_payload,
        content_type="application/json",
    )
    assert res_hidden.status_code == 403


# ---------------------------------------------------------------------------
# 4. Return View Tests (/lti/deep-link/{session_id}/return/)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deep_link_return_view_form_and_csp(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/courses/101/deep-link",
        expires_at=timezone.now() + timedelta(minutes=30),
    )

    res = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "mock-signed-jwt-token"},
    )
    assert res.status_code == 200
    assert res["Content-Type"].startswith("text/html")

    csp = res["Content-Security-Policy"]
    assert "form-action https://lms.example.test" in csp
    assert "script-src 'nonce-" in csp

    body = res.content.decode("utf-8")
    assert 'action="https://lms.example.test/courses/101/deep-link"' in body
    assert 'value="mock-signed-jwt-token"' in body
    assert 'document.getElementById("lti-dl-form").submit()' in body
    assert "Return to course" in body

    # Missing JWT returns 400
    res_missing = client.post(f"/lti/deep-link/{session.id}/return/", {})
    assert res_missing.status_code == 400
