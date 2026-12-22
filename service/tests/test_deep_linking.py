"""Tests for LTI 1.3 Deep Linking 2.0 claims, sessions, picker API, and signed response."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client, override_settings
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage.accounts.models import User
from engage.events.models import ContextEvent, Event
from engage.events.services import associate_event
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
from engage.organizations.models import ContextOrganization, Membership, Organization
from engage.organizations.services import associate_organization
from engage.secret_store import generate_key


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


def _elevated_grant(
    client: Client,
    user: User,
    context: LTIContext,
    *,
    roles: list[str] | None = None,
    elevated_expires_at: Any = None,
    revoked: bool = False,
) -> LaunchGrant:
    client.force_login(user)
    session = client.session
    if not session.session_key:
        session.save()
    session_digest = _digest(session.session_key)

    now = timezone.now()
    if elevated_expires_at is None:
        elevated_expires_at = now + timedelta(minutes=30)

    grant = LaunchGrant.objects.create(
        user=user,
        session_key=session_digest,
        registration=context.deployment.registration,
        deployment=context.deployment,
        context=context,
        resource_link_id="rl-test",
        recognized_roles=roles or [f"{ROLE_PREFIX}Instructor"],
        expires_at=now + timedelta(hours=1),
        elevated_role_expires_at=elevated_expires_at,
        revoked_at=now if revoked else None,
    )
    return grant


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
    doc_targets: Any = "default",
    data: Any = "custom-opaque-data",
    accept_multiple: bool = False,
) -> dict[str, Any]:
    now = timezone.now().timestamp()
    if roles is None:
        roles = [f"{ROLE_PREFIX}Instructor"]
    if accept_types is None:
        accept_types = ["ltiResourceLink"]

    dl_settings: dict[str, Any] = {
        "deep_link_return_url": return_url,
        "accept_types": accept_types,
        "data": data,
        "accept_multiple": accept_multiple,
    }
    if doc_targets == "default":
        dl_settings["accept_presentation_document_targets"] = ["window"]
    elif doc_targets is not None:
        dl_settings["accept_presentation_document_targets"] = doc_targets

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
        DEEP_LINKING_SETTINGS_CLAIM: dl_settings,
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
def test_deep_linking_doc_targets_must_include_window(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    """Engage launches in a new window, so the picker must accept window; iframe alone is out."""
    attempt = _attempt(registration)

    claims_iframe = _dl_claims(attempt, deployment, doc_targets=["iframe"])
    with pytest.raises(LTIValidationError, match="must include window"):
        validate_launch_claims(claims_iframe, registration, attempt)

    claims_both = _dl_claims(attempt, deployment, doc_targets=["iframe", "window"])
    assert validate_launch_claims(claims_both, registration, attempt).deep_linking is not None

    claims_none = _dl_claims(attempt, deployment, doc_targets=None)
    with pytest.raises(LTIValidationError, match="must be a list"):
        validate_launch_claims(claims_none, registration, attempt)

    claims_invalid = _dl_claims(attempt, deployment, doc_targets="not-a-list")
    with pytest.raises(
        LTIValidationError, match="accept_presentation_document_targets must be a list"
    ):
        validate_launch_claims(claims_invalid, registration, attempt)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("debug", "allow_insecure"), [(False, False), (False, True), (True, True), (True, False)]
)
def test_deep_linking_origin_check_never_waived(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    debug: bool,
    allow_insecure: bool,
    settings: Any,
) -> None:
    """A foreign return origin is refused under every DEBUG and insecure-dev combination."""
    settings.DEBUG = debug
    settings.ENGAGE_ALLOW_INSECURE_DEV = allow_insecure
    attempt = _attempt(registration)
    claims = _dl_claims(attempt, deployment, return_url="https://attacker.example.com/dl/return")

    with pytest.raises(
        LTIValidationError, match="deep_link_return_url origin must match registration issuer"
    ):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
@override_settings(DEBUG=False, ENGAGE_ALLOW_INSECURE_DEV=False)
def test_deep_linking_return_url_origin_validation(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)

    # Matching domain
    claims_ok = _dl_claims(attempt, deployment, return_url="https://lms.example.test/dl/return")
    assert validate_launch_claims(claims_ok, registration, attempt).deep_linking is not None

    # Subdomain of issuer
    claims_sub = _dl_claims(
        attempt, deployment, return_url="https://courses.lms.example.test/dl/return"
    )
    assert validate_launch_claims(claims_sub, registration, attempt).deep_linking is not None

    # Foreign origin rejected in production
    claims_bad = _dl_claims(
        attempt, deployment, return_url="https://attacker.example.com/dl/return"
    )
    with pytest.raises(
        LTIValidationError, match="deep_link_return_url origin must match registration issuer"
    ):
        validate_launch_claims(claims_bad, registration, attempt)


@pytest.mark.django_db
def test_deep_linking_data_claim_serialization(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    attempt = _attempt(registration)

    # Dict data claim serialized to JSON
    dict_payload = {"custom_key": "val", "count": 42}
    claims_dict = _dl_claims(attempt, deployment, data=dict_payload)
    launch_dict = validate_launch_claims(claims_dict, registration, attempt)
    assert launch_dict.deep_linking is not None
    assert json.loads(launch_dict.deep_linking["data"]) == dict_payload

    # List data claim serialized to JSON
    list_payload = ["item1", "item2"]
    claims_list = _dl_claims(attempt, deployment, data=list_payload)
    launch_list = validate_launch_claims(claims_list, registration, attempt)
    assert launch_list.deep_linking is not None
    assert json.loads(launch_list.deep_linking["data"]) == list_payload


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
    assert res["Location"] == f"/c/{context.id}/clubs/{club.slug}"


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
    assert res["Location"] == f"/c/{context.id}/404"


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
    assert res["Location"] == f"/c/{context.id}/events/{club_event.id}"


@pytest.mark.django_db
def test_continue_path_traversal_context_id_quoted(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    instructor: User,
    club: Organization,
) -> None:
    traversal_context = LTIContext.objects.create(
        deployment=deployment,
        context_id="../../malicious/path",
        title="Malicious Context",
        label="Evil",
    )
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)

    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=traversal_context,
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
    # The URL carries the context's primary key, so the course id never reaches the path at all.
    assert res["Location"] == f"/c/{traversal_context.id}/clubs/{club.slug}"
    assert "malicious" not in res["Location"]
    assert "/../" not in res["Location"]
    assert "//" not in res["Location"]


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

    # Owner without elevated grant -> 403 Forbidden
    client.force_login(instructor)
    res_no_grant = client.get(f"/api/v1/deep-links/{session.id}/")
    assert res_no_grant.status_code == 403

    # Owner with elevated grant -> 200 OK
    _elevated_grant(client, instructor, context)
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
    _elevated_grant(client, instructor, context)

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
def test_deep_link_event_candidates_show_the_time_in_the_zone_of_the_event(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club_event: Event,
    settings: Any,
) -> None:
    """The text follows the event's own zone and names it, also when the campus uses another."""
    settings.TIME_ZONE = "Asia/Dubai"
    Event.objects.filter(pk=club_event.pk).update(
        starts_at=datetime(2030, 10, 1, 21, 30, tzinfo=UTC),
        ends_at=datetime(2030, 10, 1, 22, 30, tzinfo=UTC),
        timezone="America/New_York",
    )
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    _elevated_grant(client, instructor, context)

    response = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=event")

    texts = {row["id"]: row["text"] for row in response.json()["results"]}
    assert texts[str(club_event.id)] == (
        f"Tue 01 Oct 2030, 17:30 America/New_York | {club_event.organization.name}"
    )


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
    _elevated_grant(client, instructor, context)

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
    assert set(resp_data) == {"form_action", "jwt"}
    jwt_token = resp_data["jwt"]

    # Verify session is consumed and signed_jwt stored
    session.refresh_from_db()
    assert session.is_consumed
    assert session.consumed_at is not None
    assert session.signed_jwt == jwt_token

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
    _elevated_grant(client, instructor, context)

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


@pytest.mark.django_db
def test_deep_link_event_picker_offers_only_published_events(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
    club_event: Event,
) -> None:
    """The picker lists published events only, even for an officer who can see a draft."""
    Membership.objects.create(
        organization=club,
        user=instructor,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    draft = Event.objects.create(
        organization=club,
        creator=instructor,
        title="Draft workshop",
        status=Event.Status.DRAFT,
        audience=Event.Audience.CAMPUS,
        starts_at=club_event.starts_at,
        ends_at=club_event.ends_at,
    )
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    _elevated_grant(client, instructor, context)

    response = client.get(f"/api/v1/deep-links/{session.id}/candidates/?type=event")

    assert response.status_code == 200
    listed = {row["id"] for row in response.json()["results"]}
    assert str(club_event.id) in listed
    assert str(draft.id) not in listed


@pytest.mark.django_db
def test_deep_link_viewset_requires_elevated_launch_grant(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
) -> None:
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_multiple=True,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    payload = {"items": [{"type": "org", "id": str(club.id)}]}

    # 1. Non-elevated learner grant -> 403
    _elevated_grant(client, instructor, context, roles=[f"{ROLE_PREFIX}Learner"])
    res_learner = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        payload,
        content_type="application/json",
    )
    assert res_learner.status_code == 403

    # 2. Expired elevated role grant -> 403
    _elevated_grant(
        client,
        instructor,
        context,
        elevated_expires_at=timezone.now() - timedelta(minutes=1),
    )
    res_expired_role = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        payload,
        content_type="application/json",
    )
    assert res_expired_role.status_code == 403

    # 3. Revoked grant -> 403
    _elevated_grant(client, instructor, context, revoked=True)
    res_revoked = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        payload,
        content_type="application/json",
    )
    assert res_revoked.status_code == 403

    # 4. Session without context does not require context grant
    session_no_ctx = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=None,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)
    res_no_ctx = client.get(f"/api/v1/deep-links/{session_no_ctx.id}/")
    assert res_no_ctx.status_code == 200

    # 5. ListField size limit (max 50 items)
    _elevated_grant(client, instructor, context)
    rotate_tool_key()
    oversized_items = [{"type": "org", "id": str(club.id)}] * 51
    res_oversized = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        {"items": oversized_items},
        content_type="application/json",
    )
    assert res_oversized.status_code == 400


# ---------------------------------------------------------------------------
# 4. Return View Tests (/lti/deep-link/{session_id}/return/)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deep_link_return_view_form_and_csp(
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
        return_url="https://lms.example.test/courses/101/deep-link",
        signed_jwt="signed-jwt-from-respond",
        consumed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=30),
    )

    # 1. Unauthenticated access -> 403
    res_unauth = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "mock-signed-jwt-token"},
    )
    assert res_unauth.status_code == 403

    # 2. Access by non-owner -> 403
    client.force_login(learner)
    res_other = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "mock-signed-jwt-token"},
    )
    assert res_other.status_code == 403

    # 3. Access by owner -> 200 with CSP frame-ancestors. A client-supplied JWT is ignored.
    client.force_login(instructor)
    res = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "mock-signed-jwt-token"},
    )
    assert res.status_code == 200
    assert res["Content-Type"].startswith("text/html")

    csp = res["Content-Security-Policy"]
    assert "frame-ancestors https://lms.example.test" in csp
    assert "form-action https://lms.example.test" in csp
    assert "script-src 'nonce-" in csp

    body = res.content.decode("utf-8")
    assert 'action="https://lms.example.test/courses/101/deep-link"' in body
    assert 'value="signed-jwt-from-respond"' in body
    assert "mock-signed-jwt-token" not in body
    assert 'document.getElementById("lti-dl-form").submit()' in body
    assert "Return to course" in body

    # 4. Fallback to session.signed_jwt when request has no JWT
    res_fallback = client.post(f"/lti/deep-link/{session.id}/return/", {})
    assert res_fallback.status_code == 200
    assert 'value="signed-jwt-from-respond"' in res_fallback.content.decode("utf-8")

    # GET request also works with fallback to session.signed_jwt
    res_get = client.get(f"/lti/deep-link/{session.id}/return/")
    assert res_get.status_code == 200
    assert 'value="signed-jwt-from-respond"' in res_get.content.decode("utf-8")

    # 5. Missing both request JWT and session.signed_jwt -> 400
    session.signed_jwt = ""
    session.save(update_fields=["signed_jwt"])
    res_missing = client.post(f"/lti/deep-link/{session.id}/return/", {})
    assert res_missing.status_code == 400

    # 6. Unconsumed session -> 400
    session.consumed_at = None
    session.save(update_fields=["consumed_at"])
    res_unconsumed = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "token"},
    )
    assert res_unconsumed.status_code == 400

    # 7. Expired session -> 400
    session.consumed_at = timezone.now()
    session.expires_at = timezone.now() - timedelta(minutes=1)
    session.save(update_fields=["consumed_at", "expires_at"])
    res_expired = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "token"},
    )
    assert res_expired.status_code == 400


@pytest.mark.django_db
def test_deep_link_return_view_xss_escaping_and_netloc_validation(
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
        return_url='https://lms.example.test/dl" onmouseover="alert(1)"',
        signed_jwt='jwt" onfocus="alert(2)',
        consumed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)

    res = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": 'token" onfocus="alert(3)"'},
    )
    assert res.status_code == 200
    body = res.content.decode("utf-8")
    assert 'action="https://lms.example.test/dl&quot; onmouseover=&quot;alert(1)&quot;"' in body
    assert 'value="jwt&quot; onfocus=&quot;alert(2)"' in body
    assert "alert(3)" not in body
    assert '" onfocus="alert' not in body
    assert '" onmouseover="alert' not in body

    # Invalid netloc returns 400
    session.return_url = "https://invalid_host<script>:8080/path"
    session.save(update_fields=["return_url"])
    res_invalid_netloc = client.post(
        f"/lti/deep-link/{session.id}/return/",
        {"JWT": "valid-token"},
    )
    assert res_invalid_netloc.status_code == 400


@pytest.mark.django_db
def test_associate_organization_and_event_consumed_deep_link_session(
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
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

    # Valid unconsumed session succeeds
    assoc_org = associate_organization(instructor, context, club, deep_link_session=session)
    assert assoc_org is not None

    assoc_ev = associate_event(instructor, context, club_event, deep_link_session=session)
    assert assoc_ev is not None

    # Consumed session is rejected
    session.consumed_at = timezone.now()
    session.save(update_fields=["consumed_at"])

    with pytest.raises(
        PermissionDenied, match="A valid unexpired deep linking session is required"
    ):
        associate_organization(instructor, context, club, deep_link_session=session)

    with pytest.raises(
        PermissionDenied, match="A valid unexpired deep linking session is required"
    ):
        associate_event(instructor, context, club_event, deep_link_session=session)


@pytest.mark.django_db
@pytest.mark.parametrize("status", [Event.Status.DRAFT, Event.Status.PENDING_REVIEW])
def test_unpublished_events_cannot_be_linked_into_a_course(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
    club_event: Event,
    status: str,
) -> None:
    """An officer may see a draft or waiting event, but it never reaches the course's LMS."""
    Membership.objects.create(
        organization=club,
        user=instructor,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    rotate_tool_key()
    club_event.status = status
    club_event.save(update_fields=["status"])
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_multiple=False,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    _elevated_grant(client, instructor, context)

    response = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        {"items": [{"type": "event", "id": str(club_event.id)}]},
        content_type="application/json",
    )

    assert response.status_code == 403
    assert not ContextEvent.objects.filter(context=context, event=club_event).exists()


@pytest.mark.django_db
def test_associate_event_refuses_an_unpublished_event(
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
    club_event: Event,
) -> None:
    """Associating a draft is refused even for its officer, with a valid deep linking session."""
    Membership.objects.create(
        organization=club,
        user=instructor,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    club_event.status = Event.Status.DRAFT
    club_event.save(update_fields=["status"])

    with pytest.raises(PermissionDenied, match="published events can be associated"):
        associate_event(instructor, context, club_event, deep_link_session=session)
    assert not ContextEvent.objects.filter(context=context, event=club_event).exists()


@pytest.mark.django_db
def test_deep_link_return_view_never_forwards_a_client_jwt(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    """A JWT sent by the client is never rendered; only the server-held signed JWT is."""
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/courses/101/deep-link",
        signed_jwt="",
        consumed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    url = f"/lti/deep-link/{session.id}/return/"
    client.force_login(instructor)

    # No server-held JWT: a forged form or JSON JWT must not stand in for it.
    forged_form = client.post(url, {"JWT": "attacker-forged-jwt"})
    assert forged_form.status_code == 400
    assert b"attacker-forged-jwt" not in forged_form.content

    forged_json = client.post(
        url,
        data=json.dumps({"JWT": "attacker-forged-jwt"}),
        content_type="application/json",
    )
    assert forged_json.status_code == 400
    assert b"attacker-forged-jwt" not in forged_json.content

    # With a server-held JWT, the forged value is still ignored.
    session.signed_jwt = "server-signed-jwt"
    session.save(update_fields=["signed_jwt"])
    res = client.post(url, {"JWT": "attacker-forged-jwt"})
    assert res.status_code == 200
    body = res.content.decode("utf-8")
    assert 'value="server-signed-jwt"' in body
    assert "attacker-forged-jwt" not in body


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["missing", "unreadable"])
def test_deep_link_respond_without_a_usable_tool_key_is_503_and_rolls_back(
    settings: Any,
    state: str,
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
) -> None:
    """With no active tool key, or one that cannot be decrypted, respond is a clean 503.

    The association is written before signing, so the failed signing must roll it back and
    leave the session open for a retry once the key exists.
    """
    if state == "unreadable":
        rotate_tool_key()
        settings.ENGAGE_SECRETS_KEYS = (generate_key(),)
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    _elevated_grant(client, instructor, context)

    res = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        {"items": [{"type": "org", "id": str(club.id)}]},
        content_type="application/json",
    )

    assert res.status_code == 503
    assert res.json()["detail"] == (
        "Deep Linking is not configured on this server. The operator must check engage_doctor."
    )
    session.refresh_from_db()
    assert not session.is_consumed
    assert session.signed_jwt == ""
    assert not ContextOrganization.objects.filter(context=context, organization=club).exists()


@pytest.mark.django_db
def test_deep_link_respond_without_public_base_url_is_503_and_rolls_back(
    client: Client,
    instructor: User,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    club: Organization,
    settings: Any,
) -> None:
    """An unset ENGAGE_PUBLIC_BASE_URL is a clean 503, not a relative launch URL or a 500."""
    rotate_tool_key()
    settings.ENGAGE_PUBLIC_BASE_URL = ""
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    _elevated_grant(client, instructor, context)

    res = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        {"items": [{"type": "org", "id": str(club.id)}]},
        content_type="application/json",
    )

    assert res.status_code == 503
    session.refresh_from_db()
    assert not session.is_consumed
    assert not ContextOrganization.objects.filter(context=context, organization=club).exists()
