"""Comprehensive tests for Milestone 8.3 (AGS 2.0 Attendance Gradebook Passback)."""

from __future__ import annotations

import gzip
import io
import json
import logging
import secrets
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import close_old_connections, connection, transaction
from django.test import Client
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser
from engage.events.models import Attendance, ContextEvent, Event, RecordSource
from engage.events.services import (
    check_in_registration,
    register_for_event,
    restore_attendance,
    seal_checkin_value,
    self_check_in,
    void_attendance,
)
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import attach_lti_identity
from engage.lti.advantage import AdvantageResponse, LTIAdvantageError
from engage.lti.ags import (
    AGS_LINEITEM_READONLY_SCOPE,
    AGS_LINEITEM_SCOPE,
    AGS_SCORE_SCOPE,
    LINEITEM_CONTAINER_MEDIA_TYPE,
    LINEITEM_MEDIA_TYPE,
    SCORE_MEDIA_TYPE,
    backfill_ags_scores_for_registration,
    bind_coupled_event_line_item,
    build_scores_url,
    claim_next_ags_score_job,
    process_ags_score_job,
    process_next_ags_score_job,
    recover_hung_ags_score_jobs,
)
from engage.lti.models import (
    AgsScoreJob,
    DeepLinkSession,
    EventLineItem,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
from engage.lti.services import (
    CORRELATION_COOKIE,
    DEEP_LINKING_CONTENT_ITEMS_CLAIM,
    DEEP_LINKING_REQUEST_MESSAGE,
    LTI_AGS_CLAIM,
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
    _digest,
    create_framed_deep_link_session,
    resolve_post_launch_destination,
    validate_launch_claims,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.organizations.models import Membership, Organization
from engage.secret_store import generate_key
from local_server import LocalServer, RecordedRequest, StubResponse

HEADER_DL = "HTTP_X_ENGAGE_DEEP_LINK"


@pytest.fixture
def registration(db: Any) -> LTIRegistration:
    """Create an enabled LTI registration."""
    return LTIRegistration.objects.create(
        issuer="https://lms.example.test",
        client_id="engage-client",
        auth_login_url="https://lms.example.test/oidc/auth",
        auth_token_url="https://lms.example.test/oauth/token",
        platform_jwks_url="https://lms.example.test/.well-known/jwks.json",
    )


@pytest.fixture
def deployment(registration: LTIRegistration) -> LTIDeployment:
    """Create an LTI deployment."""
    return LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")


@pytest.fixture
def context(deployment: LTIDeployment) -> LTIContext:
    """Create an LTI context with AGS capabilities."""
    return LTIContext.objects.create(
        deployment=deployment,
        context_id="course-101",
        title="Software Engineering",
        label="CS101",
        ags_lineitems_url="https://lms.example.test/api/ags/101/lineitems",
        ags_scopes=[AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE],
    )


@pytest.fixture
def instructor(db: Any) -> User:
    """Create an instructor user."""
    return User.objects.create_user(
        email="instructor@example.edu",
        display_name="Prof Ada",
    )


@pytest.fixture
def learner(db: Any) -> User:
    """Create a learner user."""
    return User.objects.create_user(
        email="learner@example.edu",
        display_name="Student Bob",
    )


@pytest.fixture
def club(instructor: User) -> Organization:
    """Create a listed organization with instructor as officer."""
    org = Organization.objects.create(
        slug="robotics-club",
        name="Robotics Club",
        created_by=instructor,
        visibility=Organization.Visibility.LISTED,
    )
    Membership.objects.create(
        organization=org,
        user=instructor,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    return org


@pytest.fixture
def event(club: Organization, instructor: User) -> Event:
    """Create a published campus event."""
    now = timezone.now()
    return Event.objects.create(
        organization=club,
        creator=instructor,
        title="Autonomous Drone Lab",
        status=Event.Status.PUBLISHED,
        audience=Event.Audience.CAMPUS,
        starts_at=now - timedelta(minutes=10),
        ends_at=now + timedelta(hours=2),
        checkin_pin=seal_checkin_value("123456"),
    )


@pytest.fixture
def second_event(club: Organization, instructor: User) -> Event:
    """Create a second published campus event."""
    now = timezone.now()
    return Event.objects.create(
        organization=club,
        creator=instructor,
        title="Sensor Calibration Workshop",
        status=Event.Status.PUBLISHED,
        audience=Event.Audience.CAMPUS,
        starts_at=now - timedelta(minutes=10),
        ends_at=now + timedelta(hours=2),
        checkin_pin=seal_checkin_value("654321"),
    )


def _attempt(
    registration: LTIRegistration,
    *,
    state: str = "state-ags",
    nonce: str = "nonce-ags",
    binding: str = "bind-ags",
) -> OIDCLoginAttempt:
    return OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(binding),
        expected_target="http://testserver/lti/launch/",
        expires_at=timezone.now() + timedelta(minutes=5),
    )


def _elevated_grant(client: Client, user: User, context: LTIContext) -> LaunchGrant:
    client.force_login(user)
    session = client.session
    if not session.session_key:
        session.save()
    now = timezone.now()
    return LaunchGrant.objects.create(
        user=user,
        session_key=_digest(session.session_key),
        registration=context.deployment.registration,
        deployment=context.deployment,
        context=context,
        resource_link_id="rl-dl",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=now + timedelta(hours=1),
        elevated_role_expires_at=now + timedelta(minutes=30),
    )


def _enroll_user(context: LTIContext, user: User, subject: str) -> Enrollment:
    reg = context.deployment.registration
    connector, _ = Connector.objects.get_or_create(
        kind=Connector.Kind.LTI_NRPS,
        registration=reg,
        defaults={"name": "NRPS", "base_url": reg.issuer},
    )
    course, _ = Course.objects.get_or_create(
        connector=connector,
        external_id=context.context_id,
        defaults={"lti_context": context, "title": context.title, "tracked": True},
    )
    if course.lti_context_id != context.pk:
        course.lti_context = context
        course.save(update_fields=["lti_context"])
    LTIIdentity.objects.get_or_create(registration=reg, subject=subject, defaults={"user": user})
    ext_user, _ = ExternalUser.objects.get_or_create(
        connector=connector,
        external_user_id=subject,
        defaults={"user": user},
    )
    if ext_user.user_id != user.pk:
        ext_user.user = user
        ext_user.save(update_fields=["user"])
    enrollment, _ = Enrollment.objects.update_or_create(
        course=course,
        external_user=ext_user,
        defaults={"role": Enrollment.Role.LEARNER, "is_active": True},
    )
    return enrollment


# ---------------------------------------------------------------------------
# 1. URL construction & AGS claim extraction
# ---------------------------------------------------------------------------


def test_build_scores_url_preserves_query_and_strips_trailing_slash() -> None:
    """Verify build_scores_url handles Moodle query strings, trailing slashes, and fragments."""
    assert (
        build_scores_url(
            "https://moodle.example.edu/mod/lti/services.php/2/lineitems/5/lineitem?type_id=5"
        )
        == "https://moodle.example.edu/mod/lti/services.php/2/lineitems/5/lineitem/scores?type_id=5"
    )
    assert (
        build_scores_url("https://lms.example.test/api/ags/101/lineitems/42/")
        == "https://lms.example.test/api/ags/101/lineitems/42/scores"
    )
    assert (
        build_scores_url("https://lms.example.test/lineitems/42#frag")
        == "https://lms.example.test/lineitems/42/scores"
    )


@pytest.mark.django_db
def test_validate_launch_claims_extracts_ags_and_discards_off_origin(
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    """AGS endpoint URLs on registration origin are kept; off-origin URLs are discarded."""
    attempt = _attempt(registration)
    now_ts = timezone.now().timestamp()
    claims = {
        "iss": registration.issuer,
        "aud": registration.client_id,
        "sub": "sub-1",
        "nonce": "nonce-ags",
        "iat": now_ts - 1,
        "exp": now_ts + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
        LTI_RESOURCE_LINK_CLAIM: {"id": "rl-1"},
        LTI_TARGET_CLAIM: attempt.expected_target,
        LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
        LTI_CONTEXT_CLAIM: {"id": "course-1", "title": "Course 1"},
        LTI_AGS_CLAIM: {
            "lineitems": "https://lms.example.test/api/ags/lineitems",
            "lineitem": "https://evil.example.net/steal-scores",
            "scope": [AGS_SCORE_SCOPE, "", 123, AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE],
        },
    }

    launch = validate_launch_claims(claims, registration, attempt)
    assert launch.ags_lineitems_url == "https://lms.example.test/api/ags/lineitems"
    assert launch.ags_lineitem_url == ""
    assert launch.ags_scopes == (AGS_SCORE_SCOPE, AGS_LINEITEM_SCOPE)


@pytest.mark.django_db
def test_concurrent_cross_event_launches_keep_distinct_lineitem_urls(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    second_event: Event,
) -> None:
    """Concurrent launches of two events in the same context never cross-bind lineitem URLs."""
    assert not hasattr(LTIContext, "ags_lineitem_url")
    li1 = EventLineItem.objects.create(
        event=event,
        context=context,
        label=event.title,
        resource_id=f"engage:event:{event.id}",
        status=EventLineItem.Status.PENDING_LINK,
    )
    li2 = EventLineItem.objects.create(
        event=second_event,
        context=context,
        label=second_event.title,
        resource_id=f"engage:event:{second_event.id}",
        status=EventLineItem.Status.PENDING_LINK,
    )

    _attempt(registration, state="s1", nonce="n1", binding="b1")
    _attempt(registration, state="s2", nonce="n2", binding="b2")
    now_ts = timezone.now().timestamp()

    def make_claims(nonce: str, rl_id: str, ev_id: Any, li_url: str) -> dict[str, Any]:
        return {
            "iss": registration.issuer,
            "aud": registration.client_id,
            "sub": "learner-1",
            "nonce": nonce,
            "iat": now_ts - 1,
            "exp": now_ts + 300,
            LTI_VERSION_CLAIM: "1.3.0",
            LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
            LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
            LTI_RESOURCE_LINK_CLAIM: {"id": rl_id},
            LTI_TARGET_CLAIM: "http://testserver/lti/launch/",
            LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
            LTI_CONTEXT_CLAIM: {"id": context.context_id, "title": context.title},
            LTI_CUSTOM_CLAIM: {"engage_target": f"event:{ev_id}"},
            LTI_AGS_CLAIM: {
                "lineitems": "https://lms.example.test/api/ags/101/lineitems",
                "lineitem": li_url,
                "scope": [AGS_SCORE_SCOPE],
            },
        }

    claims_by_state = {
        "s1": make_claims(
            "n1", "rl-ev-1", event.id, "https://lms.example.test/api/ags/101/lineitems/11"
        ),
        "s2": make_claims(
            "n2", "rl-ev-2", second_event.id, "https://lms.example.test/api/ags/101/lineitems/22"
        ),
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda r, _reg: claims_by_state[r.POST["state"]],
    )

    client.cookies[CORRELATION_COOKIE] = "b1"
    resp1 = client.post("/lti/launch/", {"state": "s1", "id_token": "tok1"})
    assert resp1.status_code == 303

    client.cookies[CORRELATION_COOKIE] = "b2"
    resp2 = client.post("/lti/launch/", {"state": "s2", "id_token": "tok2"})
    assert resp2.status_code == 303

    pending_launches = list(PendingLaunch.objects.order_by("created_at"))
    assert len(pending_launches) == 2
    assert {p.ags_lineitem_url for p in pending_launches} == {
        "https://lms.example.test/api/ags/101/lineitems/11",
        "https://lms.example.test/api/ags/101/lineitems/22",
    }

    li1.refresh_from_db()
    li2.refresh_from_db()
    assert li1.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/11"
    assert li1.resource_link_id == "rl-ev-1"
    assert li1.status == EventLineItem.Status.ACTIVE
    assert li2.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/22"
    assert li2.resource_link_id == "rl-ev-2"
    assert li2.status == EventLineItem.Status.ACTIVE


# ---------------------------------------------------------------------------
# 2. Deep Linking accept_lineitem, can_create_lineitem, & framed intent creation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_accept_lineitem_copied_in_both_window_and_framed_dl_flows(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
) -> None:
    """Window and framed Deep Linking helpers both copy accept_lineitem."""
    now = timezone.now()
    pending_win = PendingLaunch.objects.create(
        token_hash=_digest("win-tok"),
        correlation_hash=_digest("win-corr"),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="inst-sub",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        message_type=DEEP_LINKING_REQUEST_MESSAGE,
        deep_linking={
            "return_url": "https://lms.example.test/dl/return",
            "data": "d",
            "accept_multiple": False,
            "accept_lineitem": True,
        },
        expires_at=now + timedelta(minutes=5),
    )
    dest = resolve_post_launch_destination(pending_win, instructor)
    assert dest.startswith("/deep-link/")
    win_session = DeepLinkSession.objects.get(user=instructor)
    assert win_session.accept_lineitem is True

    pending_framed = PendingLaunch.objects.create(
        token_hash=_digest("frame-tok"),
        correlation_hash=_digest("frame-corr"),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="unknown-inst-sub",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        document_target="iframe",
        message_type=DEEP_LINKING_REQUEST_MESSAGE,
        deep_linking={
            "return_url": "https://lms.example.test/dl/return",
            "data": "d",
            "accept_multiple": False,
            "accept_lineitem": True,
        },
        expires_at=now + timedelta(minutes=5),
    )
    framed_session, _ = create_framed_deep_link_session(pending_framed)
    assert framed_session.user is None
    assert framed_session.accept_lineitem is True


@pytest.mark.django_db
def test_deep_link_can_create_lineitem_and_signed_lineitem_claim(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    instructor: User,
    club: Organization,
    event: Event,
) -> None:
    """DeepLinkViewSet exposes can_create_lineitem, validates selection, and signs lineItem."""
    tool_key = rotate_tool_key()
    _elevated_grant(client, instructor, context)

    # 1. Context with score scope -> can_create_lineitem=True
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_lineitem=True,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    resp = client.get(f"/api/v1/deep-links/{session.id}/")
    assert resp.status_code == 200
    assert resp.json()["can_create_lineitem"] is True

    # Rejects org with create_line_item=True
    bad_org = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        data=json.dumps({"items": [{"type": "org", "id": str(club.id)}], "create_line_item": True}),
        content_type="application/json",
    )
    assert bad_org.status_code == 400

    # Succeeds for single event with create_line_item=True
    ok_resp = client.post(
        f"/api/v1/deep-links/{session.id}/respond/",
        data=json.dumps(
            {"items": [{"type": "event", "id": str(event.id)}], "create_line_item": True}
        ),
        content_type="application/json",
    )
    assert ok_resp.status_code == 200
    pub_key = RSAAlgorithm.from_jwk(json.dumps(tool_key.public_jwk))
    decoded = jwt.decode(
        ok_resp.json()["jwt"],
        pub_key,
        algorithms=["RS256"],
        audience=registration.issuer,
    )
    content_item = decoded[DEEP_LINKING_CONTENT_ITEMS_CLAIM][0]
    assert content_item["lineItem"] == {
        "scoreMaximum": 1.0,
        "label": event.title,
        "resourceId": f"engage:event:{event.id}",
        "tag": "attendance",
    }
    line_item = EventLineItem.objects.get(event=event, context=context)
    assert line_item.status == EventLineItem.Status.PENDING_LINK
    assert line_item.resource_id == f"engage:event:{event.id}"
    assert line_item.tag == "attendance"
    assert line_item.created_by == instructor

    # 2. Context with empty ags_scopes (Moodle initial DL) -> can_create_lineitem=True
    context.ags_scopes = []
    context.ags_lineitems_url = ""
    context.save(update_fields=["ags_scopes", "ags_lineitems_url"])
    session_moodle = DeepLinkSession.objects.create(
        user=instructor,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_lineitem=True,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    assert (
        client.get(f"/api/v1/deep-links/{session_moodle.id}/").json()["can_create_lineitem"] is True
    )

    # 3. Context whose ags_scopes explicitly omits score -> can_create_lineitem=False
    context.ags_scopes = [AGS_LINEITEM_READONLY_SCOPE]
    context.save(update_fields=["ags_scopes"])
    assert (
        client.get(f"/api/v1/deep-links/{session_moodle.id}/").json()["can_create_lineitem"]
        is False
    )
    refused = client.post(
        f"/api/v1/deep-links/{session_moodle.id}/respond/",
        data=json.dumps(
            {"items": [{"type": "event", "id": str(event.id)}], "create_line_item": True}
        ),
        content_type="application/json",
    )
    assert refused.status_code == 400


@pytest.mark.django_db
def test_framed_deep_link_without_user_creates_pending_line_item_and_preserves_disabled(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    second_event: Event,
) -> None:
    """Framed picker with user=None creates EventLineItem and keeps DISABLED rows."""
    rotate_tool_key()
    raw_token = secrets.token_hex(16)
    DeepLinkSession.objects.create(
        user=None,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_lineitem=True,
        framed=True,
        token_hash=_digest(raw_token),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    resp = client.post(
        "/api/v1/deep-links/current/respond/",
        data=json.dumps(
            {"items": [{"type": "event", "id": str(event.id)}], "create_line_item": True}
        ),
        content_type="application/json",
        **{HEADER_DL: raw_token},
    )
    assert resp.status_code == 200
    li = EventLineItem.objects.get(event=event, context=context)
    assert li.status == EventLineItem.Status.PENDING_LINK
    assert li.created_by is None

    # Disabled row must remain disabled
    disabled_li = EventLineItem.objects.create(
        event=second_event,
        context=context,
        status=EventLineItem.Status.DISABLED,
    )
    raw_token_2 = secrets.token_hex(16)
    DeepLinkSession.objects.create(
        user=None,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        accept_lineitem=True,
        framed=True,
        token_hash=_digest(raw_token_2),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    resp2 = client.post(
        "/api/v1/deep-links/current/respond/",
        data=json.dumps(
            {"items": [{"type": "event", "id": str(second_event.id)}], "create_line_item": True}
        ),
        content_type="application/json",
        **{HEADER_DL: raw_token_2},
    )
    assert resp2.status_code == 200
    disabled_li.refresh_from_db()
    assert disabled_li.status == EventLineItem.Status.DISABLED


# ---------------------------------------------------------------------------
# 3. Coupled launch binding, learner guard, & missing_lineitem requeue
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_coupled_launch_requeues_missing_lineitem_and_never_creates_for_learner(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    second_event: Event,
    learner: User,
) -> None:
    """Coupled launch binds lineitem_url, requeues skipped jobs, and guards learners."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_id=f"engage:event:{event.id}",
        status=EventLineItem.Status.PENDING_LINK,
    )
    skipped_job = AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=timezone.now(),
        status=AgsScoreJob.Status.SKIPPED,
        attempts=2,
        finished_at=timezone.now(),
        error_code="missing_lineitem",
        error_detail="Missing",
    )

    ContextEvent.objects.create(context=context, event=second_event)

    _attempt(registration, state="s-learn", nonce="n-learn", binding="b-learn")
    _attempt(registration, state="s-bind", nonce="n-bind", binding="b-bind")
    now_ts = timezone.now().timestamp()

    claims_map = {
        "s-learn": {
            "iss": registration.issuer,
            "aud": registration.client_id,
            "sub": "learner-sub",
            "nonce": "n-learn",
            "iat": now_ts - 1,
            "exp": now_ts + 300,
            LTI_VERSION_CLAIM: "1.3.0",
            LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
            LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
            LTI_RESOURCE_LINK_CLAIM: {"id": "rl-second"},
            LTI_TARGET_CLAIM: "http://testserver/lti/launch/",
            LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
            LTI_CONTEXT_CLAIM: {"id": context.context_id},
            LTI_CUSTOM_CLAIM: {"engage_target": f"event:{second_event.id}"},
            LTI_AGS_CLAIM: {
                "lineitem": "https://lms.example.test/api/ags/101/lineitems/999",
                "scope": [AGS_SCORE_SCOPE],
            },
        },
        "s-bind": {
            "iss": registration.issuer,
            "aud": registration.client_id,
            "sub": "learner-sub",
            "nonce": "n-bind",
            "iat": now_ts - 1,
            "exp": now_ts + 300,
            LTI_VERSION_CLAIM: "1.3.0",
            LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
            LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
            LTI_RESOURCE_LINK_CLAIM: {"id": "rl-first"},
            LTI_TARGET_CLAIM: "http://testserver/lti/launch/",
            LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
            LTI_CONTEXT_CLAIM: {"id": context.context_id},
            LTI_CUSTOM_CLAIM: {"engage_target": f"event:{event.id}"},
            LTI_AGS_CLAIM: {
                "lineitem": "https://lms.example.test/api/ags/101/lineitems/101",
                "scope": [AGS_SCORE_SCOPE],
            },
        },
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda r, _reg: claims_map[r.POST["state"]],
    )

    client.cookies[CORRELATION_COOKIE] = "b-learn"
    assert client.post("/lti/launch/", {"state": "s-learn", "id_token": "t1"}).status_code == 303
    assert not EventLineItem.objects.filter(event=second_event, context=context).exists()

    client.cookies[CORRELATION_COOKIE] = "b-bind"
    assert client.post("/lti/launch/", {"state": "s-bind", "id_token": "t2"}).status_code == 303

    li.refresh_from_db()
    assert li.status == EventLineItem.Status.ACTIVE
    assert li.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/101"
    assert li.resource_link_id == "rl-first"

    skipped_job.refresh_from_db()
    assert skipped_job.status == AgsScoreJob.Status.QUEUED
    assert skipped_job.attempts == 0
    assert skipped_job.finished_at is None
    assert skipped_job.error_code == ""


# ---------------------------------------------------------------------------
# 4. Discovery/creation fallback, privacy filter, & LaunchGrant logout coalesce
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_lineitem_discovery_preserves_query_and_creates_when_active(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    event: Event,
    learner: User,
) -> None:
    """Lineitem lookup queries with existing query params and falls back to POST only for ACTIVE."""
    ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id="moodle-2",
        ags_lineitems_url="https://lms.example.test/mod/lti/services.php/2/lineitems?type_id=5",
        ags_scopes=[AGS_LINEITEM_SCOPE, AGS_LINEITEM_READONLY_SCOPE, AGS_SCORE_SCOPE],
    )
    _enroll_user(ctx, learner, "sub-bob")
    li = EventLineItem.objects.create(
        event=event,
        context=ctx,
        resource_link_id="rl-moodle",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        label=event.title,
        status=EventLineItem.Status.PENDING_LINK,
    )
    now = timezone.now()
    AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=2),
        not_before=now - timedelta(seconds=1),
    )

    calls: list[tuple[str, str, dict[str, str] | None, Any]] = []

    def fake_request_pending(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: Any,
        headers: Any = None,
        json_body: Any = None,
    ) -> AdvantageResponse:
        calls.append((method, url, dict(headers or {}), json_body))
        return AdvantageResponse(status_code=200, headers={}, body=b"[]")

    # While PENDING_LINK, lookup miss must NOT POST to avoid duplicates during DL linking
    # Queries by resource_link_id first, then falls back to (resource_id, tag) separately.
    with patch("engage.lti.ags.advantage_request", side_effect=fake_request_pending):
        processed = process_next_ags_score_job(now=now)

    assert processed is not None
    assert processed.status == AgsScoreJob.Status.SKIPPED
    assert processed.error_code == "missing_lineitem"
    assert len(calls) == 2
    assert calls[0][0] == "GET"
    assert "type_id=5" in calls[0][1]
    assert "resource_link_id=rl-moodle" in calls[0][1]
    assert "resource_id=" not in calls[0][1]
    assert "tag=" not in calls[0][1]
    assert calls[0][2]["Accept"] == LINEITEM_CONTAINER_MEDIA_TYPE
    assert calls[1][0] == "GET"
    assert "type_id=5" in calls[1][1]
    assert "resource_link_id=" not in calls[1][1]
    assert f"resource_id=engage%3Aevent%3A{event.id}" in calls[1][1]
    assert "tag=attendance" in calls[1][1]

    # Once ACTIVE, lookup miss falls back to POST and delivers score
    li.status = EventLineItem.Status.ACTIVE
    li.save(update_fields=["status"])
    processed.status = AgsScoreJob.Status.QUEUED
    processed.not_before = now - timedelta(seconds=1)
    processed.save(update_fields=["status", "not_before"])

    calls.clear()

    def fake_request_active(
        reg: LTIRegistration,
        method: str,
        url: str,
        *,
        scopes: Any,
        headers: Any = None,
        json_body: Any = None,
    ) -> AdvantageResponse:
        calls.append((method, url, dict(headers or {}), json_body))
        if method == "GET":
            return AdvantageResponse(status_code=200, headers={}, body=b"[]")
        if method == "POST" and url == ctx.ags_lineitems_url:
            return AdvantageResponse(
                status_code=201,
                headers={},
                body=json.dumps(
                    {
                        "id": "https://lms.example.test/mod/lti/services.php/2/lineitems/77/lineitem?type_id=5"
                    }
                ).encode("utf-8"),
            )
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=fake_request_active):
        delivered = process_next_ags_score_job(now=now)

    assert delivered is not None
    assert delivered.status == AgsScoreJob.Status.SUCCEEDED
    li.refresh_from_db()
    assert (
        li.lineitem_url
        == "https://lms.example.test/mod/lti/services.php/2/lineitems/77/lineitem?type_id=5"
    )
    assert [c[0] for c in calls] == ["GET", "GET", "POST", "POST"]
    assert calls[2][2]["Content-Type"] == LINEITEM_MEDIA_TYPE
    assert calls[2][2]["Accept"] == LINEITEM_MEDIA_TYPE
    assert (
        calls[3][1]
        == "https://lms.example.test/mod/lti/services.php/2/lineitems/77/lineitem/scores?type_id=5"
    )
    assert calls[3][2]["Content-Type"] == SCORE_MEDIA_TYPE


@pytest.mark.django_db
@pytest.mark.parametrize("status_code", [403, 404])
def test_lineitem_resolution_terminal_4xx_skips_with_http_code_instead_of_missing_lineitem(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    event: Event,
    learner: User,
    status_code: int,
) -> None:
    """Non-retryable 403/404 during lineitem GET/POST marks job SKIPPED with http_403/http_404."""
    ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id=f"ctx-term-{status_code}",
        ags_lineitems_url="https://lms.example.test/api/ags/term/lineitems",
        ags_scopes=[AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE],
    )
    _enroll_user(ctx, learner, "sub-term")
    li = EventLineItem.objects.create(
        event=event,
        context=ctx,
        resource_link_id="rl-term",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    now = timezone.now()
    job = AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=2),
        not_before=now - timedelta(seconds=1),
    )

    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(status_code=status_code, headers={}, body=b""),
    ):
        res = process_next_ags_score_job(now=now)
    assert res is not None
    assert res.status == AgsScoreJob.Status.SKIPPED
    assert res.error_code == f"http_{status_code}"

    # Also test 403/404 on POST create after GET returns []
    job.status = AgsScoreJob.Status.QUEUED
    job.not_before = now - timedelta(seconds=1)
    job.save(update_fields=["status", "not_before"])

    def get_empty_post_error(
        reg: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        if method == "GET":
            return AdvantageResponse(status_code=200, headers={}, body=b"[]")
        return AdvantageResponse(status_code=status_code, headers={}, body=b"")

    with patch("engage.lti.ags.advantage_request", side_effect=get_empty_post_error):
        res_post = process_next_ags_score_job(now=now)
    assert res_post is not None
    assert res_post.status == AgsScoreJob.Status.SKIPPED
    assert res_post.error_code == f"http_{status_code}"


@pytest.mark.django_db
def test_multi_context_privacy_filter_and_logout_during_coalesce(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    learner: User,
) -> None:
    """Only enrolled/space-member/valid-grant contexts receive scores across logout."""
    other_ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id="course-999",
        title="Unrelated Course",
        ags_lineitems_url="https://lms.example.test/api/ags/999/lineitems",
        ags_scopes=[AGS_SCORE_SCOPE],
    )
    li_other = EventLineItem.objects.create(
        event=event,
        context=other_ctx,
        lineitem_url="https://lms.example.test/api/ags/999/lineitems/1",
        status=EventLineItem.Status.ACTIVE,
    )
    li_main = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/1",
        status=EventLineItem.Status.ACTIVE,
    )
    LTIIdentity.objects.create(registration=registration, subject="sub-bob", user=learner)

    # Learner checks in with a LaunchGrant on `context`, then logs out 200ms later during coalesce!
    now = timezone.now()
    grant = LaunchGrant.objects.create(
        user=learner,
        session_key="sess-hash",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=now + timedelta(hours=1),
    )
    LaunchGrant.objects.filter(pk=grant.pk).update(issued_at=now - timedelta(seconds=10))

    job_main = AgsScoreJob.objects.create(
        line_item=li_main,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
        not_before=now + timedelta(seconds=1),
    )
    job_other = AgsScoreJob.objects.create(
        line_item=li_other,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
        not_before=now + timedelta(seconds=1),
    )
    # Logout revokes grant at now + 0.2s (after event_timestamp, before not_before)
    grant.revoked_at = now + timedelta(milliseconds=200)
    grant.save(update_fields=["revoked_at"])

    sent_urls: list[str] = []

    def fake_post(reg: LTIRegistration, method: str, url: str, **kwargs: Any) -> AdvantageResponse:
        sent_urls.append(url)
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=fake_post):
        run_at = now + timedelta(seconds=2)
        process_next_ags_score_job(now=run_at)
        process_next_ags_score_job(now=run_at)

    job_main.refresh_from_db()
    job_other.refresh_from_db()
    assert job_main.status == AgsScoreJob.Status.SUCCEEDED
    assert job_other.status == AgsScoreJob.Status.SKIPPED
    assert job_other.error_code == "not_in_context"
    assert sent_urls == ["https://lms.example.test/api/ags/101/lineitems/1/scores"]

    # Course space Membership also grants context membership
    space = Organization.objects.create(
        slug="cs999-space",
        name="CS999 Space",
        kind=Organization.Kind.COURSE_SPACE,
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        registration=registration,
        name="NRPS Space",
        base_url=registration.issuer,
    )
    Course.objects.create(
        connector=connector,
        external_id="course-999",
        lti_context=other_ctx,
        space=space,
        tracked=True,
    )
    Membership.objects.create(
        organization=space,
        user=learner,
        state=Membership.State.ACTIVE,
    )
    job_other.status = AgsScoreJob.Status.QUEUED
    job_other.not_before = run_at
    job_other.save(update_fields=["status", "not_before"])

    with patch("engage.lti.ags.advantage_request", side_effect=fake_post):
        process_next_ags_score_job(now=run_at + timedelta(seconds=1))
    job_other.refresh_from_db()
    assert job_other.status == AgsScoreJob.Status.SUCCEEDED


# ---------------------------------------------------------------------------
# 5. Attendance hooks, 1s monotonic coalescing, mid-flight supersession, & hung recovery
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_attendance_lifecycle_coalesces_with_monotonic_1s_timestamps(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """check_in, void, restore coalesce cleanly and self_check_in skips failed PINs."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")

    # Wrong PIN does NOT enqueue
    with pytest.raises(ValidationError):
        self_check_in(learner, event, "000000")
    assert not AgsScoreJob.objects.filter(line_item=li, user=learner).exists()

    # Successful self check-in queues PRESENT
    att = self_check_in(learner, event, "123456")
    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    assert job.target_state == AgsScoreJob.TargetState.PRESENT
    assert job.revision == 1
    ts1 = job.event_timestamp

    # Rapid void + restore within the same second advances monotonically at 1s resolution
    att = void_attendance(instructor, att)
    job.refresh_from_db()
    assert job.target_state == AgsScoreJob.TargetState.VOIDED
    assert job.revision == 2
    ts2 = job.event_timestamp
    assert ts2.replace(microsecond=0) >= ts1.replace(microsecond=0) + timedelta(seconds=1)

    # Repeating void_attendance is a no-op
    void_attendance(instructor, att)
    job.refresh_from_db()
    assert job.revision == 2

    # Restore uses current monotonic now (never old checked_in_at)
    old_checked_in_at = att.checked_in_at
    restore_attendance(instructor, att)
    job.refresh_from_db()
    assert job.target_state == AgsScoreJob.TargetState.PRESENT
    assert job.revision == 3
    ts3 = job.event_timestamp
    assert ts3.replace(microsecond=0) >= ts2.replace(microsecond=0) + timedelta(seconds=1)
    assert ts3 > old_checked_in_at


@pytest.mark.django_db
def test_midflight_running_revision_supersession_on_2xx_and_5xx(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Voiding while RUNNING keeps status=RUNNING and requeues on both 2xx and 5xx."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")
    reg = register_for_event(event, learner)
    att = check_in_registration(instructor, reg)

    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    claimed = claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))
    assert claimed is not None
    assert claimed.status == AgsScoreJob.Status.RUNNING
    assert claimed.revision == 1

    def supersede_with_void(*args: Any, **kwargs: Any) -> AdvantageResponse:
        # Simulate concurrent void while HTTP POST for PRESENT is in flight
        void_attendance(instructor, att)
        mid = AgsScoreJob.objects.get(pk=claimed.pk)
        assert mid.status == AgsScoreJob.Status.RUNNING
        assert mid.revision == 2
        assert mid.target_state == AgsScoreJob.TargetState.VOIDED
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=supersede_with_void):
        after = process_ags_score_job(claimed, now=timezone.now())

    assert after.status == AgsScoreJob.Status.QUEUED
    assert after.revision == 2
    assert after.attempts == 0
    assert after.claimed_at is None
    assert after.last_sent_timestamp == claimed.event_timestamp

    # Now claim revision=2 and simulate supersede (restore) during a 503 failure
    claimed2 = claim_next_ags_score_job(now=after.not_before + timedelta(seconds=1))
    assert claimed2 is not None
    assert claimed2.revision == 2
    assert claimed2.target_state == AgsScoreJob.TargetState.VOIDED

    def supersede_with_restore_and_503(*args: Any, **kwargs: Any) -> AdvantageResponse:
        restore_attendance(instructor, att)
        return AdvantageResponse(status_code=503, headers={}, body=b"unavailable")

    with patch("engage.lti.ags.advantage_request", side_effect=supersede_with_restore_and_503):
        after2 = process_ags_score_job(claimed2, now=timezone.now())

    assert after2.status == AgsScoreJob.Status.QUEUED
    assert after2.revision == 3
    assert after2.target_state == AgsScoreJob.TargetState.PRESENT
    assert after2.attempts == 0
    assert after2.error_code == ""

    # Deliver final revision=3 cleanly
    sent_payloads: list[dict[str, Any]] = []

    def deliver_ok(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        sent_payloads.append(kwargs["json_body"])
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=deliver_ok):
        final_job = process_next_ags_score_job(now=after2.not_before + timedelta(seconds=1))

    assert final_job is not None
    assert final_job.status == AgsScoreJob.Status.SUCCEEDED
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["scoreGiven"] == 1.0
    assert sent_payloads[0]["activityProgress"] == "Completed"
    assert sent_payloads[0]["gradingProgress"] == "FullyGraded"


@pytest.mark.django_db
def test_retry_backoff_terminal_statuses_and_hung_recovery(
    context: LTIContext,
    event: Event,
    learner: User,
) -> None:
    """Verify 401->FAILED, 400->SKIPPED, 5xx->backoff/FAILED, and 30-minute hung recovery."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")
    now = timezone.now()
    job = AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=5),
        not_before=now - timedelta(seconds=1),
    )

    # 1. Transient LTIAdvantageError retries then fails at attempt 5
    with patch("engage.lti.ags.advantage_request", side_effect=LTIAdvantageError("timeout")):
        for expected_attempt in range(1, 5):
            res = process_next_ags_score_job(now=now)
            assert res is not None
            assert res.status == AgsScoreJob.Status.QUEUED
            assert res.attempts == expected_attempt
            now = res.not_before + timedelta(seconds=1)
        final_fail = process_next_ags_score_job(now=now)
        assert final_fail is not None
        assert final_fail.status == AgsScoreJob.Status.FAILED
        assert final_fail.attempts == 5

    # 2. Persistent 401 -> FAILED(auth_failed)
    job.status = AgsScoreJob.Status.QUEUED
    job.attempts = 0
    job.not_before = now
    job.save()
    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(status_code=401, headers={}, body=b""),
    ):
        auth_fail = process_next_ags_score_job(now=now)
    assert auth_fail is not None
    assert auth_fail.status == AgsScoreJob.Status.FAILED
    assert auth_fail.error_code == "auth_failed"

    # 3. 422 -> SKIPPED(http_422)
    job.status = AgsScoreJob.Status.QUEUED
    job.not_before = now
    job.save()
    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(status_code=422, headers={}, body=b""),
    ):
        skipped = process_next_ags_score_job(now=now)
    assert skipped is not None
    assert skipped.status == AgsScoreJob.Status.SKIPPED
    assert skipped.error_code == "http_422"

    # 4. 30-minute hung recovery -> requeued and delivered
    job.status = AgsScoreJob.Status.RUNNING
    job.claimed_at = now - timedelta(minutes=31)
    job.attempts = 0
    job.save()
    recovered = recover_hung_ags_score_jobs(now=now)
    assert recovered == 1
    job.refresh_from_db()
    assert job.status == AgsScoreJob.Status.QUEUED
    assert job.claimed_at is None
    assert job.attempts == 1


# ---------------------------------------------------------------------------
# 6. Identity adoption & management commands (engage_sync, engage_purge_expired)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_attach_lti_identity_transfers_and_dedupes_ags_score_jobs(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    second_event: Event,
) -> None:
    """attach_lti_identity transfers AgsScoreJobs and resolves timestamp collisions."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus OAuth",
        base_url="https://lms.example.test",
        client_id="cid",
        client_secret_env="SECRET",
    )
    orphan = User.objects.create_user(email=None, display_name="Orphan LTI")
    oauth_user = User.objects.create_user(email="real@example.edu", display_name="Real OAuth")
    ProviderAccount.objects.create(provider=provider, external_user_id="ext-1", user=oauth_user)
    LTIIdentity.objects.create(registration=registration, subject="sub-orphan", user=orphan)

    li1 = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/1",
        status=EventLineItem.Status.ACTIVE,
    )
    li2 = EventLineItem.objects.create(
        event=second_event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/2",
        status=EventLineItem.Status.ACTIVE,
    )

    now = timezone.now()
    # Non-colliding job on li1 (only orphan)
    orphan_job_1 = AgsScoreJob.objects.create(
        line_item=li1,
        user=orphan,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
    )
    # Colliding job on li2: orphan has newer event_timestamp while oauth_user is RUNNING
    oauth_job_2 = AgsScoreJob.objects.create(
        line_item=li2,
        user=oauth_user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=10),
        last_sent_timestamp=now - timedelta(seconds=10),
        status=AgsScoreJob.Status.RUNNING,
        claimed_at=now - timedelta(seconds=2),
        revision=1,
    )
    orphan_job_2 = AgsScoreJob.objects.create(
        line_item=li2,
        user=orphan,
        target_state=AgsScoreJob.TargetState.VOIDED,
        event_timestamp=now,
        revision=2,
    )

    pending = PendingLaunch.objects.create(
        token_hash=_digest("adopt-tok"),
        correlation_hash=_digest("adopt-corr"),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="sub-orphan",
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=now + timedelta(minutes=5),
    )

    result_user = attach_lti_identity(pending, oauth_user)
    assert result_user.pk == oauth_user.pk

    orphan_job_1.refresh_from_db()
    assert orphan_job_1.user_id == oauth_user.pk

    assert not AgsScoreJob.objects.filter(pk=orphan_job_2.pk).exists()
    oauth_job_2.refresh_from_db()
    assert oauth_job_2.user_id == oauth_user.pk
    assert oauth_job_2.target_state == AgsScoreJob.TargetState.VOIDED
    assert oauth_job_2.event_timestamp == now
    assert oauth_job_2.status == AgsScoreJob.Status.RUNNING
    assert oauth_job_2.revision == 3


@pytest.mark.django_db
def test_engage_sync_once_drains_ags_and_purge_expired_cleans_terminal_jobs(
    context: LTIContext,
    event: Event,
    learner: User,
) -> None:
    """engage_sync --once drains AgsScoreJobs and engage_purge_expired cleans old jobs."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")
    now = timezone.now()
    due_job = AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=5),
        not_before=now - timedelta(seconds=1),
    )

    out = io.StringIO()
    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(status_code=200, headers={}, body=b"{}"),
    ):
        call_command("engage_sync", once=True, stdout=out)

    due_job.refresh_from_db()
    assert due_job.status == AgsScoreJob.Status.SUCCEEDED
    assert "Drained 1 AGS score job(s)." in out.getvalue()

    # Recent SUCCEEDED job must NOT be purged; old terminal job MUST be purged
    call_command("engage_purge_expired", stdout=io.StringIO())
    assert AgsScoreJob.objects.filter(pk=due_job.pk).exists()

    due_job.finished_at = now - timedelta(days=31)
    due_job.save(update_fields=["finished_at"])
    purge_out = io.StringIO()
    call_command("engage_purge_expired", stdout=purge_out)
    assert not AgsScoreJob.objects.filter(pk=due_job.pk).exists()
    assert "AgsScoreJob: 1 row(s) purged." in purge_out.getvalue()


@pytest.mark.django_db
def test_stale_claim_after_hung_recovery_does_not_clobber_recovered_outcome(
    context: LTIContext,
    event: Event,
    learner: User,
) -> None:
    """Late completion of a hung worker must never overwrite W2's recovered state or timestamps."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")
    t0 = timezone.now().replace(microsecond=0)
    AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=t0 - timedelta(seconds=5),
        not_before=t0 - timedelta(seconds=1),
    )

    worker1_job = claim_next_ags_score_job(now=t0)
    assert worker1_job is not None
    assert worker1_job.claimed_at == t0

    # 31 minutes later, W2 recovers the hung job, claims it, and completes SUCCEEDED
    t_recover = t0 + timedelta(minutes=31)
    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(status_code=200, headers={}, body=b"{}"),
    ):
        worker2_res = process_next_ags_score_job(now=t_recover)
    assert worker2_res is not None
    assert worker2_res.status == AgsScoreJob.Status.SUCCEEDED
    expected_finished = worker2_res.finished_at
    expected_sent = worker2_res.last_sent_timestamp

    # Now original W1 finishes late across 503 (retry), 401 (fail), 422 (skip), and 200 (success):
    # none of them may clobber W2's SUCCEEDED status or timestamps.
    for code in (503, 401, 422, 200):
        with patch(
            "engage.lti.ags.advantage_request",
            return_value=AdvantageResponse(status_code=code, headers={}, body=b"{}"),
        ):
            late = process_ags_score_job(worker1_job, now=t_recover + timedelta(seconds=5))
        assert late is not None
        assert late.status == AgsScoreJob.Status.SUCCEEDED
        assert late.finished_at == expected_finished
        assert late.last_sent_timestamp == expected_sent
        assert late.attempts == 1


@pytest.mark.django_db
def test_launch_grant_logout_during_1s_coalesce_still_posts_both_scores(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Check-in + same-second void + LaunchGrant logout before not_before posts BOTH scores."""
    EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/9",
        status=EventLineItem.Status.ACTIVE,
    )
    LTIIdentity.objects.create(registration=registration, subject="sub-bob", user=learner)

    base = timezone.now().replace(microsecond=100_000)
    grant = LaunchGrant.objects.create(
        user=learner,
        session_key="sess-hash-1",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=base + timedelta(hours=1),
    )
    LaunchGrant.objects.filter(pk=grant.pk).update(issued_at=base - timedelta(seconds=10))

    reg = register_for_event(event, learner)
    posted_scores: list[float] = []

    def capture_score(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        posted_scores.append(float(kwargs["json_body"]["scoreGiven"]))
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    # 1. Learner checks in at base, and PRESENT (1.0) is delivered at base + 1.1s
    with patch("engage.events.services.timezone.now", return_value=base):
        att = check_in_registration(instructor, reg)
    with patch("engage.lti.ags.advantage_request", side_effect=capture_score):
        first_res = process_next_ags_score_job(now=base + timedelta(seconds=1, milliseconds=100))
    assert first_res is not None
    assert first_res.status == AgsScoreJob.Status.SUCCEEDED

    # 2. Restore & deliver at base+3.1s so last_sent_timestamp is sec+3s, then void in same sec
    with patch("engage.events.services.timezone.now", return_value=base + timedelta(seconds=2)):
        att = void_attendance(instructor, att)
    with patch(
        "engage.events.services.timezone.now",
        return_value=base + timedelta(seconds=2, milliseconds=100),
    ):
        att = restore_attendance(instructor, att)
    # Restore pushed event_timestamp to sec+3s; not_before is sec3 + 200ms.
    sec3 = base.replace(microsecond=0) + timedelta(seconds=3)
    posted_scores.clear()
    with patch("engage.lti.ags.advantage_request", side_effect=capture_score):
        restored_res = process_next_ags_score_job(now=sec3 + timedelta(milliseconds=300))
    assert restored_res is not None
    assert restored_res.status == AgsScoreJob.Status.SUCCEEDED
    assert restored_res.last_sent_timestamp == sec3

    # At sec3 + 0.4s (same second as last_sent_timestamp = sec3), officer voids:
    # event_timestamp becomes sec3 + 1s, not_before = sec3 + 1.4s, observed_at = sec3 + 0.4s.
    with patch(
        "engage.events.services.timezone.now",
        return_value=sec3 + timedelta(milliseconds=400),
    ):
        void_attendance(instructor, att)

    # Learner logs out at sec3 + 0.6s (after observed_at, before event_timestamp and not_before)
    grant.revoked_at = sec3 + timedelta(milliseconds=600)
    grant.save(update_fields=["revoked_at"])

    with patch("engage.lti.ags.advantage_request", side_effect=capture_score):
        void_res = process_next_ags_score_job(now=sec3 + timedelta(seconds=2))

    assert void_res is not None
    assert void_res.status == AgsScoreJob.Status.SUCCEEDED
    assert posted_scores == [1.0, 0.0]

    # Also verify direct check-in + same-second void + immediate LaunchGrant logout coalesces to 0.0
    learner2 = User.objects.create_user(email="learner2@example.edu", display_name="Learner 2")
    LTIIdentity.objects.create(registration=registration, subject="sub-l2", user=learner2)
    t0 = sec3 + timedelta(seconds=10)
    grant2 = LaunchGrant.objects.create(
        user=learner2,
        session_key="sess-hash-2",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=t0 + timedelta(hours=1),
    )
    LaunchGrant.objects.filter(pk=grant2.pk).update(issued_at=t0 - timedelta(seconds=10))
    reg2 = register_for_event(event, learner2)
    with patch("engage.events.services.timezone.now", return_value=t0):
        att2 = check_in_registration(instructor, reg2)
    with patch(
        "engage.events.services.timezone.now",
        return_value=t0 + timedelta(milliseconds=200),
    ):
        void_attendance(instructor, att2)
    grant2.revoked_at = t0 + timedelta(milliseconds=500)
    grant2.save(update_fields=["revoked_at"])

    coalesced_scores: list[float] = []

    def capture_coalesced(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        coalesced_scores.append(float(kwargs["json_body"]["scoreGiven"]))
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=capture_coalesced):
        c_res = process_next_ags_score_job(now=t0 + timedelta(seconds=2))
    assert c_res is not None
    assert c_res.status == AgsScoreJob.Status.SUCCEEDED
    assert coalesced_scores == [0.0]


@pytest.mark.django_db
def test_attach_lti_identity_deletes_running_old_job_cleanly_without_does_not_exist(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
) -> None:
    """Deleting a RUNNING old_job on orphan adoption never crashes the active AGS worker."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus OAuth Adopt",
        base_url="https://lms.example.test",
        client_id="cid-adopt",
        client_secret_env="SECRET_ADOPT",
    )
    orphan = User.objects.create_user(email=None, display_name="Orphan Running")
    oauth_user = User.objects.create_user(email="real-adopt@example.edu", display_name="Real User")
    ProviderAccount.objects.create(provider=provider, external_user_id="ext-adopt", user=oauth_user)
    LTIIdentity.objects.create(registration=registration, subject="sub-running-old", user=orphan)
    now = timezone.now()
    grant = LaunchGrant.objects.create(
        user=orphan,
        session_key="sess-orphan-running",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=now + timedelta(hours=1),
    )
    LaunchGrant.objects.filter(pk=grant.pk).update(issued_at=now - timedelta(seconds=10))

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/55",
        status=EventLineItem.Status.ACTIVE,
    )
    old_job = AgsScoreJob.objects.create(
        line_item=li,
        user=orphan,
        target_state=AgsScoreJob.TargetState.VOIDED,
        event_timestamp=now,
        observed_at=now,
        status=AgsScoreJob.Status.RUNNING,
        claimed_at=now - timedelta(seconds=1),
        revision=2,
    )
    target_job = AgsScoreJob.objects.create(
        line_item=li,
        user=oauth_user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=10),
        observed_at=now - timedelta(seconds=10),
        last_sent_timestamp=now - timedelta(seconds=10),
        status=AgsScoreJob.Status.SUCCEEDED,
        finished_at=now - timedelta(seconds=9),
        revision=1,
    )
    pending = PendingLaunch.objects.create(
        token_hash=_digest("adopt-running-old"),
        correlation_hash=_digest("adopt-running-corr"),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="sub-running-old",
        resource_link_id="rl-1",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=now + timedelta(minutes=5),
    )

    def adopt_during_http(*args: Any, **kwargs: Any) -> AdvantageResponse:
        attach_lti_identity(pending, oauth_user)
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=adopt_during_http):
        res = process_ags_score_job(old_job, now=now)

    assert res is None
    assert not AgsScoreJob.objects.filter(pk=old_job.pk).exists()
    target_job.refresh_from_db()
    assert target_job.status == AgsScoreJob.Status.QUEUED
    assert target_job.target_state == AgsScoreJob.TargetState.VOIDED
    assert target_job.event_timestamp == now
    assert target_job.observed_at == now
    assert target_job.revision == 3


@pytest.mark.django_db(transaction=True)
def test_postgres_claim_next_ags_score_job_skip_locked_claims_distinct_jobs(
    context: LTIContext,
    event: Event,
    second_event: Event,
    learner: User,
) -> None:
    """PostgreSQL: SKIP LOCKED claims distinct queued jobs across 2 threads without overlap."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    li1 = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/1",
        status=EventLineItem.Status.ACTIVE,
    )
    li2 = EventLineItem.objects.create(
        event=second_event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/2",
        status=EventLineItem.Status.ACTIVE,
    )
    now = timezone.now()
    j1 = AgsScoreJob.objects.create(
        line_item=li1,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=5),
        not_before=now - timedelta(seconds=2),
    )
    j2 = AgsScoreJob.objects.create(
        line_item=li2,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=4),
        not_before=now - timedelta(seconds=1),
    )

    barrier = threading.Barrier(2, timeout=5.0)

    def claim_worker(_idx: int) -> Any:
        close_old_connections()
        try:
            barrier.wait()
            job = claim_next_ags_score_job(now=now)
            return job.pk if job is not None else None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed_ids = list(executor.map(claim_worker, range(2)))

    assert set(claimed_ids) == {j1.pk, j2.pk}
    assert claim_next_ags_score_job(now=now) is None


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_enqueue_while_running_triggers_post_http_supersession_requeue(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """PostgreSQL: concurrent void_attendance while RUNNING triggers post-HTTP requeue."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/10",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-pg-super")
    reg = register_for_event(event, learner)
    att = check_in_registration(instructor, reg)

    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    claimed = claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))
    assert claimed is not None

    http_entered = threading.Event()
    void_finished = threading.Event()

    def slow_http(*args: Any, **kwargs: Any) -> AdvantageResponse:
        http_entered.set()
        assert void_finished.wait(timeout=5.0)
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    def worker_process() -> AgsScoreJob | None:
        close_old_connections()
        try:
            with patch("engage.lti.ags.advantage_request", side_effect=slow_http):
                return process_ags_score_job(claimed, now=timezone.now())
        finally:
            close_old_connections()

    def officer_void() -> None:
        close_old_connections()
        try:
            assert http_entered.wait(timeout=5.0)
            void_attendance(instructor, att)
        finally:
            void_finished.set()
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        f_proc = executor.submit(worker_process)
        f_void = executor.submit(officer_void)
        res = f_proc.result(timeout=10.0)
        f_void.result(timeout=10.0)

    assert res is not None
    assert res.status == AgsScoreJob.Status.QUEUED
    assert res.target_state == AgsScoreJob.TargetState.VOIDED
    assert res.revision == 2
    assert res.last_sent_timestamp == claimed.event_timestamp


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_attendance_bind_and_identity_adoption_no_deadlocks_or_does_not_exist(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    event: Event,
    instructor: User,
) -> None:
    """PostgreSQL: concurrent void/restore, bind_coupled_event_line_item, and adoption."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    provider = LoginProvider.objects.create(
        kind="openedx",
        name="PG Adopt OAuth",
        base_url="https://lms.example.test",
        client_id="cid-pg-adopt",
        client_secret_env="SECRET_PG_ADOPT",
    )
    orphan = User.objects.create_user(email=None, display_name="PG Orphan")
    oauth_user = User.objects.create_user(email="pg-oauth@example.edu", display_name="PG OAuth")
    ProviderAccount.objects.create(provider=provider, external_user_id="ext-pg", user=oauth_user)
    LTIIdentity.objects.create(registration=registration, subject="sub-pg-adopt", user=orphan)
    _enroll_user(context, oauth_user, "sub-pg-adopt")

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        status=EventLineItem.Status.PENDING_LINK,
    )
    reg = register_for_event(event, orphan)
    att = check_in_registration(instructor, reg)
    AgsScoreJob.objects.filter(line_item=li, user=orphan).update(
        status=AgsScoreJob.Status.SKIPPED,
        error_code="missing_lineitem",
    )
    AgsScoreJob.objects.create(
        line_item=li,
        user=oauth_user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=timezone.now() - timedelta(seconds=30),
        status=AgsScoreJob.Status.SUCCEEDED,
        finished_at=timezone.now() - timedelta(seconds=25),
    )

    pending = PendingLaunch.objects.create(
        token_hash=_digest("pg-adopt-tok"),
        correlation_hash=_digest("pg-adopt-corr"),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="sub-pg-adopt",
        resource_link_id="rl-pg",
        recognized_roles=[f"{ROLE_PREFIX}Learner"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    barrier = threading.Barrier(3, timeout=5.0)

    def t_attendance() -> None:
        close_old_connections()
        try:
            barrier.wait()
            locked_att = void_attendance(instructor, att)
            restore_attendance(instructor, locked_att)
        finally:
            close_old_connections()

    def t_bind() -> None:
        close_old_connections()
        try:
            barrier.wait()
            with transaction.atomic():
                bind_coupled_event_line_item(
                    context=LTIContext.objects.get(pk=context.pk),
                    engage_target=f"event:{event.id}",
                    resource_link_id="rl-pg",
                    ags_lineitem_url="https://lms.example.test/api/ags/101/lineitems/88",
                    recognized_roles=[f"{ROLE_PREFIX}Instructor"],
                )
        finally:
            close_old_connections()

    def t_adopt() -> None:
        close_old_connections()
        try:
            barrier.wait()
            attach_lti_identity(PendingLaunch.objects.get(pk=pending.pk), oauth_user)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [
            executor.submit(t_attendance),
            executor.submit(t_bind),
            executor.submit(t_adopt),
        ]
        for fut in futures:
            fut.result(timeout=10.0)

    li.refresh_from_db()
    assert li.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/88"
    assert li.status == EventLineItem.Status.ACTIVE
    assert LTIIdentity.objects.get(registration=registration, subject="sub-pg-adopt").user_id == (
        oauth_user.pk
    )
    assert not AgsScoreJob.objects.filter(line_item=li, user=orphan).exists()
    merged = AgsScoreJob.objects.get(line_item=li, user=oauth_user)
    assert merged.status == AgsScoreJob.Status.QUEUED


@pytest.mark.django_db
def test_lineitems_get_pagination_matches_on_second_page_with_relative_link(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Multi-page Link: rel=next pagination resolves relative URLs and matches on page 2."""
    context.ags_scopes = [AGS_LINEITEM_READONLY_SCOPE, AGS_SCORE_SCOPE]
    context.save(update_fields=["ags_scopes"])

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-page2",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-page2")
    reg = register_for_event(event, learner)
    check_in_registration(instructor, reg)

    requested_urls: list[str] = []

    def fake_request(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        requested_urls.append(f"{method} {url}")
        if method == "GET" and "page=2" not in url:
            return AdvantageResponse(
                status_code=200,
                headers={"Link": '</api/ags/101/lineitems?page=2>; rel="next"'},
                body=json.dumps(
                    [{"id": "https://lms.example.test/api/ags/101/lineitems/other"}]
                ).encode(),
            )
        if method == "GET" and "page=2" in url:
            return AdvantageResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    [
                        {
                            "id": "https://lms.example.test/api/ags/101/lineitems/found-on-p2",
                            "resourceLinkId": "rl-page2",
                        }
                    ]
                ).encode(),
            )
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    with patch("engage.lti.ags.advantage_request", side_effect=fake_request):
        res = process_ags_score_job(
            claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))  # type: ignore[arg-type]
        )

    assert res is not None
    assert res.status == AgsScoreJob.Status.SUCCEEDED
    li.refresh_from_db()
    assert li.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/found-on-p2"
    assert any(
        "GET https://lms.example.test/api/ags/101/lineitems?page=2" == u for u in requested_urls
    )
    assert any(
        "POST https://lms.example.test/api/ags/101/lineitems/found-on-p2/scores" == u
        for u in requested_urls
    )


@pytest.mark.django_db
def test_lineitems_get_pagination_rejects_cross_origin_and_cycles(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Reject off-origin and cyclic Link: rel=next pagination headers."""
    context.ags_scopes = [AGS_LINEITEM_READONLY_SCOPE, AGS_SCORE_SCOPE]
    context.save(update_fields=["ags_scopes"])

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-badpage",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-badpage")
    reg = register_for_event(event, learner)
    check_in_registration(instructor, reg)

    job = AgsScoreJob.objects.get(line_item=li, user=learner)
    with patch(
        "engage.lti.ags.advantage_request",
        return_value=AdvantageResponse(
            status_code=200,
            headers={"Link": '<https://evil.example.test/lineitems?page=2>; rel="next"'},
            body=b"[]",
        ),
    ):
        res = process_ags_score_job(
            claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))  # type: ignore[arg-type]
        )
    assert res is not None
    assert res.status == AgsScoreJob.Status.SKIPPED
    assert res.error_code == "disallowed_service_url"


@pytest.mark.django_db
def test_resolve_lineitem_url_rechecks_db_inside_lock_and_avoids_duplicate_post(
    context: LTIContext,
    event: Event,
) -> None:
    """Unit lock test: if another caller populates lineitem_url while waiting, no GET/POST runs."""
    from contextlib import contextmanager

    from engage.lti.ags import _lineitem_resolution_lock, _resolve_lineitem_url

    context.ags_scopes = [AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE]
    context.save(update_fields=["ags_scopes"])
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-lock-unit",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    stale_li = EventLineItem.objects.select_related(
        "event",
        "context",
        "context__deployment",
        "context__deployment__registration",
    ).get(pk=li.pk)

    @contextmanager
    def simulate_concurrent_writer(line_item_pk: Any) -> Any:
        with _lineitem_resolution_lock(line_item_pk):
            EventLineItem.objects.filter(pk=line_item_pk).update(
                lineitem_url="https://lms.example.test/api/ags/101/lineitems/winner"
            )
            yield

    with (
        patch("engage.lti.ags._lineitem_resolution_lock", side_effect=simulate_concurrent_writer),
        patch("engage.lti.ags.advantage_request") as mock_req,
    ):
        resolved = _resolve_lineitem_url(stale_li)

    assert resolved == "https://lms.example.test/api/ags/101/lineitems/winner"
    mock_req.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_resolve_lineitem_url_sends_single_post(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """PostgreSQL: concurrent jobs for the same EventLineItem send only ONE POST /lineitems."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL concurrency")

    context.ags_scopes = [AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE]
    context.save(update_fields=["ags_scopes"])

    learner2 = User.objects.create_user(email="learner2-concurrent@example.edu")
    _enroll_user(context, learner, "sub-conc-1")
    _enroll_user(context, learner2, "sub-conc-2")

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-conc",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    reg1 = register_for_event(event, learner)
    reg2 = register_for_event(event, learner2)
    check_in_registration(instructor, reg1)
    check_in_registration(instructor, reg2)

    jobs = list(AgsScoreJob.objects.filter(line_item=li).order_by("pk"))
    assert len(jobs) == 2
    claim_time = max(j.not_before for j in jobs) + timedelta(seconds=1)
    claimed1 = claim_next_ags_score_job(now=claim_time)
    claimed2 = claim_next_ags_score_job(now=claim_time)
    assert claimed1 is not None and claimed2 is not None

    post_lineitems_count = 0
    count_lock = threading.Lock()
    entered_post = threading.Event()

    def fake_request(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        nonlocal post_lineitems_count
        if method == "GET":
            return AdvantageResponse(status_code=200, headers={}, body=b"[]")
        if method == "POST" and url == context.ags_lineitems_url:
            entered_post.set()
            with count_lock:
                post_lineitems_count += 1
            return AdvantageResponse(
                status_code=201,
                headers={},
                body=json.dumps(
                    {"id": "https://lms.example.test/api/ags/101/lineitems/single-post"}
                ).encode(),
            )
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    def run_job(job_obj: AgsScoreJob) -> AgsScoreJob | None:
        close_old_connections()
        try:
            return process_ags_score_job(job_obj, now=timezone.now())
        finally:
            close_old_connections()

    with patch("engage.lti.ags.advantage_request", side_effect=fake_request):
        with ThreadPoolExecutor(max_workers=2) as executor:
            f1 = executor.submit(run_job, claimed1)
            assert entered_post.wait(timeout=5.0)
            f2 = executor.submit(run_job, claimed2)
            r1 = f1.result(timeout=10.0)
            r2 = f2.result(timeout=10.0)

    assert r1 is not None and r1.status == AgsScoreJob.Status.SUCCEEDED
    assert r2 is not None and r2.status == AgsScoreJob.Status.SUCCEEDED
    assert post_lineitems_count == 1


@pytest.mark.django_db
def test_multi_placement_resource_links_create_two_line_items_and_jobs(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Two distinct resource_link_id placements in one context get separate line items and jobs."""
    ContextEvent.objects.create(context=context, event=event, created_by=instructor)
    placeholder = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="",
        status=EventLineItem.Status.PENDING_LINK,
    )

    with transaction.atomic():
        li1 = bind_coupled_event_line_item(
            context=context,
            engage_target=f"event:{event.id}",
            resource_link_id="rl-place-1",
            ags_lineitem_url="https://lms.example.test/api/ags/101/lineitems/p1",
            recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        )
        li2 = bind_coupled_event_line_item(
            context=context,
            engage_target=f"event:{event.id}",
            resource_link_id="rl-place-2",
            ags_lineitem_url="https://lms.example.test/api/ags/101/lineitems/p2",
            recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        )

    assert li1 is not None and li1.pk == placeholder.pk
    assert li2 is not None and li2.pk != placeholder.pk
    assert EventLineItem.objects.filter(event=event, context=context).count() == 2

    _enroll_user(context, learner, "sub-multi")
    reg = register_for_event(event, learner)
    att = check_in_registration(instructor, reg)
    assert (
        AgsScoreJob.objects.filter(
            user=learner, target_state=AgsScoreJob.TargetState.PRESENT
        ).count()
        == 2
    )

    void_attendance(instructor, att)
    assert (
        AgsScoreJob.objects.filter(
            user=learner, target_state=AgsScoreJob.TargetState.VOIDED
        ).count()
        == 2
    )


@pytest.mark.django_db
def test_approve_registration_backfills_attendance_recorded_while_disabled(
    registration: LTIRegistration,
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Check-in and void recorded while disabled back-fill when approve_registration enables it."""
    from engage.lti.services import approve_registration

    staff = User.objects.create_user(email="staff-backfill@example.edu", is_staff=True)
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-bf",
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/bf",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bf-1")
    learner2 = User.objects.create_user(email="learner2-bf@example.edu")
    _enroll_user(context, learner2, "sub-bf-2")

    registration.enabled = False
    registration.save(update_fields=["enabled"])

    reg1 = register_for_event(event, learner)
    check_in_registration(instructor, reg1)
    reg2 = register_for_event(event, learner2)
    att2 = check_in_registration(instructor, reg2)
    void_attendance(instructor, att2)
    imported_learner = User.objects.create_user(email="learner3-bf@example.edu")
    _enroll_user(context, imported_learner, "sub-bf-3")
    imported = check_in_registration(instructor, register_for_event(event, imported_learner))
    Attendance.objects.filter(pk=imported.pk).update(source=RecordSource.IMPORTED)

    assert AgsScoreJob.objects.filter(line_item=li).count() == 0
    assert backfill_ags_scores_for_registration(registration) == 0

    assert approve_registration(registration, approved_by=staff) is True

    job1 = AgsScoreJob.objects.get(line_item=li, user=learner)
    assert job1.status == AgsScoreJob.Status.QUEUED
    assert job1.target_state == AgsScoreJob.TargetState.PRESENT

    job2 = AgsScoreJob.objects.get(line_item=li, user=learner2)
    assert job2.status == AgsScoreJob.Status.QUEUED
    assert job2.target_state == AgsScoreJob.TargetState.VOIDED
    # An imported check-in was not verified by Engage, so it never becomes a grade.
    assert not AgsScoreJob.objects.filter(user=imported_learner).exists()


@pytest.mark.django_db
def test_process_ags_score_job_picks_newest_lti_identity_by_last_seen_at(
    registration: LTIRegistration,
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Multiple LTIIdentity rows for one user deterministically use the newest last_seen_at."""
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/ident",
        status=EventLineItem.Status.ACTIVE,
    )
    now = timezone.now()
    old_id = LTIIdentity.objects.create(registration=registration, subject="sub-old", user=learner)
    new_id = LTIIdentity.objects.create(registration=registration, subject="sub-new", user=learner)
    LTIIdentity.objects.filter(pk=old_id.pk).update(last_seen_at=now - timedelta(days=2))
    LTIIdentity.objects.filter(pk=new_id.pk).update(last_seen_at=now - timedelta(minutes=5))
    LaunchGrant.objects.create(
        user=learner,
        session_key="sess-ident",
        registration=registration,
        deployment=context.deployment,
        context=context,
        resource_link_id="rl-ident",
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=1),
    )

    reg = register_for_event(event, learner)
    check_in_registration(instructor, reg)
    job = AgsScoreJob.objects.get(line_item=li, user=learner)

    sent_user_ids: list[str] = []

    def fake_request(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        sent_user_ids.append(kwargs["json_body"]["userId"])
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=fake_request):
        res = process_ags_score_job(
            claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))  # type: ignore[arg-type]
        )

    assert res is not None and res.status == AgsScoreJob.Status.SUCCEEDED
    assert sent_user_ids == ["sub-new"]


@pytest.mark.django_db
def test_resource_id_fallback_does_not_bind_to_other_placement_resource_link(
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Fallback (resourceId, tag) matching ignores entries bound to a different resourceLinkId."""
    context.ags_scopes = [AGS_LINEITEM_SCOPE, AGS_SCORE_SCOPE]
    context.save(update_fields=["ags_scopes"])

    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-placement-a",
        resource_id=f"engage:event:{event.id}",
        tag="attendance",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-rl-guard")
    reg = register_for_event(event, learner)
    check_in_registration(instructor, reg)
    job = AgsScoreJob.objects.get(line_item=li, user=learner)

    created_payloads: list[dict[str, Any]] = []

    def fake_request(
        reg_obj: LTIRegistration, method: str, url: str, **kwargs: Any
    ) -> AdvantageResponse:
        if method == "GET":
            return AdvantageResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    [
                        {
                            "id": "https://lms.example.test/api/ags/101/lineitems/other-placement",
                            "resourceId": f"engage:event:{event.id}",
                            "tag": "attendance",
                            "resourceLinkId": "rl-placement-b",
                        }
                    ]
                ).encode(),
            )
        if method == "POST" and url == context.ags_lineitems_url:
            created_payloads.append(kwargs["json_body"])
            return AdvantageResponse(
                status_code=201,
                headers={},
                body=json.dumps(
                    {"id": "https://lms.example.test/api/ags/101/lineitems/placement-a"}
                ).encode(),
            )
        return AdvantageResponse(status_code=200, headers={}, body=b"{}")

    with patch("engage.lti.ags.advantage_request", side_effect=fake_request):
        res = process_ags_score_job(
            claim_next_ags_score_job(now=job.not_before + timedelta(seconds=1))  # type: ignore[arg-type]
        )

    assert res is not None and res.status == AgsScoreJob.Status.SUCCEEDED
    li.refresh_from_db()
    assert li.lineitem_url == "https://lms.example.test/api/ags/101/lineitems/placement-a"
    assert len(created_payloads) == 1
    assert created_payloads[0]["resourceLinkId"] == "rl-placement-a"


@pytest.mark.django_db
def test_grades_lost_to_an_unreadable_signing_key_are_sent_after_the_registration_is_reenabled(
    registration: LTIRegistration,
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
    settings: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Five attempts with a wrong secrets key fail the grade; the documented recovery sends it."""
    from engage.lti.services import approve_registration

    rotate_tool_key()
    EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/unreadable",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-unreadable")
    check_in_registration(instructor, register_for_event(event, learner))
    job = AgsScoreJob.objects.get(user=learner)

    working_keys = settings.ENGAGE_SECRETS_KEYS
    settings.ENGAGE_SECRETS_KEYS = (generate_key(),)
    with caplog.at_level(logging.WARNING, logger="engage.lti.ags"):
        for _attempt in range(5):
            job.refresh_from_db()
            process_next_ags_score_job(now=job.not_before + timedelta(seconds=1))
    job.refresh_from_db()
    assert (job.status, job.error_code) == (AgsScoreJob.Status.FAILED, "tool_key_unreadable")
    [warning] = caplog.records
    assert str(job.pk) in warning.getMessage()
    assert learner.display_name not in warning.getMessage()

    settings.ENGAGE_SECRETS_KEYS = working_keys
    registration.enabled = False
    registration.save(update_fields=["enabled"])
    staff = User.objects.create_user(email="staff-unreadable@example.edu", is_staff=True)
    assert approve_registration(registration, approved_by=staff) is True
    job.refresh_from_db()
    assert (job.status, job.attempts, job.error_code) == (AgsScoreJob.Status.QUEUED, 0, "")

    sent: list[str] = []

    def lms(method: str, url: str, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        sent.append(url)
        body = {"access_token": "t", "token_type": "bearer", "expires_in": 60}
        return 200, {}, json.dumps(body).encode()

    # Patched below the token request, so the restored key really signs the client assertion.
    with patch("engage.lti.advantage._send_manual_request", side_effect=lms):
        processed = process_next_ags_score_job(now=job.not_before + timedelta(seconds=1))
    assert processed is not None and processed.status == AgsScoreJob.Status.SUCCEEDED
    assert sent == [registration.auth_token_url, f"{job.line_item.lineitem_url}/scores"]


@pytest.mark.django_db
def test_backfill_requeues_registration_disabled_but_skips_unrelated_terminal_failures(
    registration: LTIRegistration,
    context: LTIContext,
    event: Event,
    instructor: User,
    learner: User,
) -> None:
    """Back-fill re-queues registration_disabled jobs and skips unchanged http_422 failures."""
    from engage.lti.services import approve_registration

    staff = User.objects.create_user(email="staff-bf-filter@example.edu", is_staff=True)
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        resource_link_id="rl-bf-filter",
        lineitem_url="https://lms.example.test/api/ags/101/lineitems/bf-filter",
        status=EventLineItem.Status.ACTIVE,
    )
    learner2 = User.objects.create_user(email="learner2-bf-filter@example.edu")
    _enroll_user(context, learner, "sub-bf-f1")
    _enroll_user(context, learner2, "sub-bf-f2")

    reg1 = register_for_event(event, learner)
    check_in_registration(instructor, reg1)
    reg2 = register_for_event(event, learner2)
    check_in_registration(instructor, reg2)

    now = timezone.now()
    AgsScoreJob.objects.filter(line_item=li, user=learner).update(
        status=AgsScoreJob.Status.FAILED,
        error_code="registration_disabled",
        error_detail="LTI registration is disabled.",
        finished_at=now,
    )
    AgsScoreJob.objects.filter(line_item=li, user=learner2).update(
        status=AgsScoreJob.Status.SKIPPED,
        error_code="http_422",
        error_detail="Platform returned non-retryable HTTP 422.",
        finished_at=now,
        event_timestamp=now + timedelta(seconds=10),
    )

    registration.enabled = False
    registration.save(update_fields=["enabled"])

    assert approve_registration(registration, approved_by=staff) is True

    requeued = AgsScoreJob.objects.get(line_item=li, user=learner)
    assert requeued.status == AgsScoreJob.Status.QUEUED
    assert requeued.error_code == ""

    untouched = AgsScoreJob.objects.get(line_item=li, user=learner2)
    assert untouched.status == AgsScoreJob.Status.SKIPPED
    assert untouched.error_code == "http_422"


@pytest.mark.django_db
@pytest.mark.parametrize("source", LTIRegistration.Source.values)
def test_score_job_sends_one_score_to_a_platform_that_compresses_every_answer(
    source: str,
    local_server: Callable[..., LocalServer],
    settings: Any,
    registration: LTIRegistration,
    context: LTIContext,
    event: Event,
    learner: User,
) -> None:
    """The platform has recorded the score, so an unread answer must not send it again."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    rotate_tool_key()

    def always_gzip(request: RecordedRequest) -> StubResponse:
        answer = {"access_token": "tok", "expires_in": 300} if request.path == "/token" else {}
        body = gzip.compress(json.dumps(answer).encode())
        return StubResponse(200, body, {"Content-Encoding": "gzip"})

    server = local_server()
    server.responder = always_gzip
    site = f"http://127.0.0.1:{server.port}"
    LTIRegistration.objects.filter(pk=registration.pk).update(
        source=source, issuer=site, auth_token_url=f"{site}/token"
    )
    li = EventLineItem.objects.create(
        event=event,
        context=context,
        lineitem_url=f"{site}/lineitems/5",
        status=EventLineItem.Status.ACTIVE,
    )
    _enroll_user(context, learner, "sub-bob")
    now = timezone.now()
    AgsScoreJob.objects.create(
        line_item=li,
        user=learner,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now - timedelta(seconds=5),
        not_before=now - timedelta(seconds=1),
    )

    job = process_next_ags_score_job(now=now)

    assert job is not None
    assert (job.status, job.error_code) == (AgsScoreJob.Status.SUCCEEDED, "")
    assert [request.path for request in server.requests] == ["/token", "/lineitems/5/scores"]
