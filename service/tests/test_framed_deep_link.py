"""Tests for the framed Deep Linking picker (stage 7.6).

Moodle runs "Select content" in a modal iframe, so the picker must work without a browser
session: a single-use bearer token, no cookies, and frameable only by the issuer.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import jwt
import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Event
from engage.lti.models import (
    DeepLinkSession,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import (
    CORRELATION_COOKIE,
    DEEP_LINKING_REQUEST_MESSAGE,
    ROLE_PREFIX,
    _digest,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.organizations.models import ContextOrganization, Membership, Organization
from test_deep_linking import _attempt, _dl_claims

HEADER = "HTTP_X_ENGAGE_DEEP_LINK"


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
def other_registration(db: Any) -> LTIRegistration:
    return LTIRegistration.objects.create(
        issuer="https://other.example.test",
        client_id="engage-client-2",
        auth_login_url="https://other.example.test/oidc/auth",
        auth_token_url="https://other.example.test/oauth/token",
        platform_jwks_url="https://other.example.test/.well-known/jwks.json",
    )


@pytest.fixture
def deployment(registration: LTIRegistration) -> LTIDeployment:
    return LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")


@pytest.fixture
def other_deployment(other_registration: LTIRegistration) -> LTIDeployment:
    return LTIDeployment.objects.create(registration=other_registration, deployment_id="dep-2")


@pytest.fixture
def context(deployment: LTIDeployment) -> LTIContext:
    return LTIContext.objects.create(
        deployment=deployment, context_id="2", title="Computer Science", label="CS"
    )


@pytest.fixture
def owner(db: Any) -> User:
    return User.objects.create_user(email="owner@example.edu", display_name="Owner")


@pytest.fixture
def listed_club(owner: User) -> Organization:
    return Organization.objects.create(
        slug="listed-club",
        name="Listed Club",
        created_by=owner,
        visibility=Organization.Visibility.LISTED,
    )


@pytest.fixture
def unlisted_club(owner: User) -> Organization:
    return Organization.objects.create(
        slug="secret-club",
        name="Secret Club",
        created_by=owner,
        visibility=Organization.Visibility.UNLISTED,
    )


def _pending(
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext | None,
    *,
    subject: str = "instructor-sub",
    document_target: str = "iframe",
    return_url: str = "https://lms.example.test/dl/return",
) -> tuple[str, str]:
    token = secrets.token_hex(32)
    correlation = secrets.token_hex(32)
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject=subject,
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        document_target=document_target,
        message_type=DEEP_LINKING_REQUEST_MESSAGE,
        deep_linking={"return_url": return_url, "data": "opaque", "accept_multiple": False},
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    return token, correlation


def _framed_session(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext | None,
    **kwargs: Any,
) -> tuple[DeepLinkSession, str]:
    """Run continue for a framed pending launch and return the minted session and raw token."""
    token, correlation = _pending(registration, deployment, context, **kwargs)
    response = client.get(f"/lti/continue/{token}/?c={correlation}")
    assert response.status_code == 302, response.content
    path = response["Location"]
    assert path.startswith("/lti/deep-link/")
    assert path.endswith("/picker")
    raw = path.split("/lti/deep-link/")[1].removesuffix("/picker")
    return DeepLinkSession.objects.get(token_hash=_digest(raw)), raw


# ---------------------------------------------------------------------------
# Launch and continue
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_launch_detects_framed_deep_linking_from_sec_fetch_dest(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    attempt = _attempt(registration, state="s-framed", binding="b-framed")
    client.cookies[CORRELATION_COOKIE] = "b-framed"
    claims = _dl_claims(attempt, deployment)
    monkeypatch.setattr("engage.lti.views.validate_signed_launch", lambda r, c: claims)

    response = client.post(
        "/lti/launch/",
        {"state": "s-framed", "id_token": "opaque"},
        HTTP_SEC_FETCH_DEST="iframe",
    )

    # No new-tab landing page: the frame goes straight to continue.
    assert response.status_code == 303
    assert response["Location"].startswith("/lti/continue/")
    assert "?c=" in response["Location"]
    pending = PendingLaunch.objects.get()
    assert pending.document_target == "iframe"
    assert settings.SESSION_COOKIE_NAME not in response.cookies


@pytest.mark.django_db
def test_launch_without_frame_signal_keeps_window_flow(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    attempt = _attempt(registration, state="s-win", binding="b-win")
    client.cookies[CORRELATION_COOKIE] = "b-win"
    claims = _dl_claims(attempt, deployment)
    monkeypatch.setattr("engage.lti.views.validate_signed_launch", lambda r, c: claims)

    response = client.post("/lti/launch/", {"state": "s-win", "id_token": "opaque"})

    assert response.status_code == 303
    assert PendingLaunch.objects.get().document_target == "window"


@pytest.mark.django_db
def test_continue_framed_writes_no_session_and_no_grant(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    token, correlation = _pending(registration, deployment, context)
    response = client.get(f"/lti/continue/{token}/?c={correlation}")

    assert response.status_code == 302
    assert settings.SESSION_COOKIE_NAME not in response.cookies
    assert settings.CSRF_COOKIE_NAME not in response.cookies
    from django.contrib.sessions.models import Session

    assert Session.objects.count() == 0
    assert response["Referrer-Policy"] == "no-referrer"
    session = DeepLinkSession.objects.get()
    assert session.framed is True
    assert session.user is None
    assert session.token_hash is not None
    assert len(session.token_hash) == 64
    assert session.token_hash not in response["Location"]
    assert session.expires_at - timezone.now() <= timedelta(minutes=30)
    assert session.expires_at - timezone.now() > timedelta(minutes=29)
    from engage.lti.models import LaunchGrant

    assert LaunchGrant.objects.count() == 0
    pending = PendingLaunch.objects.get()
    assert pending.consumed_at is not None


@pytest.mark.django_db
def test_continue_framed_resolves_user_only_from_lti_identity(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    # Same email as the LMS-supplied one, but no LTIIdentity: must NOT be linked.
    User.objects.create_user(email="instructor@example.edu", display_name="By email")
    linked = User.objects.create_user(email="linked@example.edu", display_name="Linked")
    LTIIdentity.objects.create(registration=registration, subject="known-sub", user=linked)

    unknown, _ = _framed_session(client, registration, deployment, context, subject="new-sub")
    known, _ = _framed_session(client, registration, deployment, context, subject="known-sub")

    assert unknown.user is None
    assert known.user == linked
    assert User.objects.count() == 2  # nothing was created or adopted


@pytest.mark.django_db
def test_continue_framed_inactive_user_is_forbidden(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    gone = User.objects.create_user(email="gone@example.edu", display_name="Gone", is_active=False)
    LTIIdentity.objects.create(registration=registration, subject="gone-sub", user=gone)
    token, correlation = _pending(registration, deployment, context, subject="gone-sub")

    response = client.get(f"/lti/continue/{token}/?c={correlation}")

    assert response.status_code == 403
    assert DeepLinkSession.objects.count() == 0


@pytest.mark.django_db
def test_continue_framed_launch_token_is_single_use(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    token, correlation = _pending(registration, deployment, context)
    assert client.get(f"/lti/continue/{token}/?c={correlation}").status_code == 302
    assert client.get(f"/lti/continue/{token}/?c={correlation}").status_code == 400
    assert DeepLinkSession.objects.count() == 1


# ---------------------------------------------------------------------------
# Picker page: framing, cookies, expiry
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_picker_page_is_framable_only_by_issuer_and_sets_no_cookie(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    _, raw = _framed_session(client, registration, deployment, context)

    response = client.get(f"/lti/deep-link/{raw}/picker")

    assert response.status_code == 200
    csp = response["Content-Security-Policy"]
    assert "frame-ancestors https://lms.example.test;" in csp
    assert "'none'" not in csp
    assert "form-action 'self' https://lms.example.test" in csp
    assert "X-Frame-Options" not in response
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert not response.cookies


@pytest.mark.django_db
def test_picker_frame_ancestors_follow_the_session_registration_not_others(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    other_registration: LTIRegistration,
) -> None:
    other_registration.enabled = True
    other_registration.save(update_fields=["enabled"])
    _, raw = _framed_session(client, registration, deployment, context)

    csp = client.get(f"/lti/deep-link/{raw}/picker")["Content-Security-Policy"]

    assert "other.example.test" not in csp


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["unknown", "expired", "consumed", "not_framed", "disabled"])
def test_picker_page_refuses_bad_tokens_and_cannot_be_framed(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    state: str,
) -> None:
    session, raw = _framed_session(client, registration, deployment, context)
    if state == "unknown":
        raw = secrets.token_hex(32)
    elif state == "expired":
        DeepLinkSession.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    elif state == "consumed":
        DeepLinkSession.objects.update(consumed_at=timezone.now())
    elif state == "not_framed":
        DeepLinkSession.objects.update(framed=False)
    else:
        LTIRegistration.objects.update(enabled=False)

    response = client.get(f"/lti/deep-link/{raw}/picker")

    assert response.status_code == 404
    assert response["Content-Security-Policy"] == "frame-ancestors 'none'"
    assert not response.cookies


# ---------------------------------------------------------------------------
# API: token scoping
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_token_reaches_the_three_deep_link_endpoints_without_cookies(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
) -> None:
    rotate_tool_key()
    session, raw = _framed_session(client, registration, deployment, context)
    extra = {HEADER: raw}

    detail = client.get("/api/v1/deep-links/current/", **extra)
    assert detail.status_code == 200
    assert detail.json()["id"] == str(session.id)
    assert not detail.cookies

    by_id = client.get(f"/api/v1/deep-links/{session.id}/", **extra)
    assert by_id.status_code == 200

    cands = client.get("/api/v1/deep-links/current/candidates/?type=org", **extra)
    assert cands.status_code == 200
    assert not cands.cookies
    assert [c["id"] for c in cands.json()["results"]] == [str(listed_club.id)]

    res = client.post(
        "/api/v1/deep-links/current/respond/",
        {"items": [{"type": "org", "id": str(listed_club.id)}]},
        content_type="application/json",
        **extra,
    )
    assert res.status_code == 200
    assert not res.cookies
    body = res.json()
    assert body["form_action"] == "https://lms.example.test/dl/return"
    claims = jwt.decode(body["jwt"], options={"verify_signature": False})
    assert claims["aud"] == "https://lms.example.test"
    assert claims["iss"] == "engage-client"
    # An unknown subject has no Engage user, so no discovery association is written.
    assert not ContextOrganization.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/auth/me/",
        "/api/v1/organizations/",
        "/api/v1/events/",
        "/api/v1/me/involvement/",
        "/api/v1/me/preferences/",
        "/api/v1/memberships/",
    ],
)
def test_token_gives_no_access_to_any_other_api(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    path: str,
) -> None:
    linked = User.objects.create_user(email="linked@example.edu", display_name="Linked")
    LTIIdentity.objects.create(registration=registration, subject="known-sub", user=linked)
    _, raw = _framed_session(client, registration, deployment, context, subject="known-sub")

    response = client.get(path, **{HEADER: raw})

    # DRF answers 403 for anonymous callers on session-only endpoints; never 2xx.
    assert response.status_code in (401, 403)
    assert settings.SESSION_COOKIE_NAME not in response.cookies


@pytest.mark.django_db
def test_token_cannot_write_to_other_apis(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    _, raw = _framed_session(client, registration, deployment, context)
    response = client.post(
        "/api/v1/organizations/",
        {"name": "Mine", "slug": "mine"},
        content_type="application/json",
        **{HEADER: raw},
    )
    assert response.status_code in (401, 403)
    assert not Organization.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["unknown", "expired", "consumed", "oversize", "not_framed"])
def test_bad_token_is_refused_on_the_deep_link_api(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    state: str,
) -> None:
    _, raw = _framed_session(client, registration, deployment, context)
    if state == "unknown":
        raw = secrets.token_hex(32)
    elif state == "expired":
        DeepLinkSession.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    elif state == "consumed":
        DeepLinkSession.objects.update(consumed_at=timezone.now())
    elif state == "oversize":
        raw = "a" * 5000
    else:
        DeepLinkSession.objects.update(framed=False)

    response = client.get("/api/v1/deep-links/current/", **{HEADER: raw})

    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_session_pk_is_not_a_credential_for_framed_sessions(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    session, _ = _framed_session(client, registration, deployment, context)
    assert client.get(f"/api/v1/deep-links/{session.id}/").status_code in (401, 403)


@pytest.mark.django_db
def test_candidates_for_a_new_identity_are_listed_only(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
    unlisted_club: Organization,
) -> None:
    _, raw = _framed_session(client, registration, deployment, context)

    cands = client.get("/api/v1/deep-links/current/candidates/?type=org", **{HEADER: raw})
    ids = [c["id"] for c in cands.json()["results"]]
    assert str(listed_club.id) in ids
    assert str(unlisted_club.id) not in ids

    # An unlisted club can not be smuggled in through respond either.
    res = client.post(
        "/api/v1/deep-links/current/respond/",
        {"items": [{"type": "org", "id": str(unlisted_club.id)}]},
        content_type="application/json",
        **{HEADER: raw},
    )
    assert res.status_code == 403
    assert DeepLinkSession.objects.get().consumed_at is None


@pytest.mark.django_db
def test_known_identity_sees_own_unlisted_clubs_and_gets_association(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    unlisted_club: Organization,
) -> None:
    rotate_tool_key()
    member = User.objects.create_user(email="member@example.edu", display_name="Member")
    Membership.objects.create(
        organization=unlisted_club, user=member, state=Membership.State.ACTIVE
    )
    LTIIdentity.objects.create(registration=registration, subject="member-sub", user=member)
    _, raw = _framed_session(client, registration, deployment, context, subject="member-sub")

    cands = client.get("/api/v1/deep-links/current/candidates/?type=org", **{HEADER: raw})
    assert str(unlisted_club.id) in [c["id"] for c in cands.json()["results"]]

    res = client.post(
        "/api/v1/deep-links/current/respond/",
        {"items": [{"type": "org", "id": str(unlisted_club.id)}]},
        content_type="application/json",
        **{HEADER: raw},
    )
    assert res.status_code == 200
    assert ContextOrganization.objects.filter(context=context, organization=unlisted_club).exists()


@pytest.mark.django_db
def test_event_candidates_work_for_framed_token(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
    owner: User,
) -> None:
    now = timezone.now()
    event = Event.objects.create(
        organization=listed_club,
        title="Open Night",
        creator=owner,
        status=Event.Status.PUBLISHED,
        audience=Event.Audience.CAMPUS,
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=1),
    )
    _, raw = _framed_session(client, registration, deployment, context)

    res = client.get("/api/v1/deep-links/current/candidates/?type=event", **{HEADER: raw})

    assert res.status_code == 200
    assert [c["id"] for c in res.json()["results"]] == [str(event.id)]


# ---------------------------------------------------------------------------
# Single use, replay, cross-registration misuse
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_respond_is_single_use_and_replay_is_refused(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
) -> None:
    rotate_tool_key()
    _, raw = _framed_session(client, registration, deployment, context)
    payload = {"items": [{"type": "org", "id": str(listed_club.id)}]}

    first = client.post(
        "/api/v1/deep-links/current/respond/",
        payload,
        content_type="application/json",
        **{HEADER: raw},
    )
    replay = client.post(
        "/api/v1/deep-links/current/respond/",
        payload,
        content_type="application/json",
        **{HEADER: raw},
    )

    assert first.status_code == 200
    assert replay.status_code in (401, 403)
    # The consumed token also stops serving the picker page and the read endpoints.
    assert client.get(f"/lti/deep-link/{raw}/picker").status_code == 404
    assert client.get("/api/v1/deep-links/current/", **{HEADER: raw}).status_code in (401, 403)


@pytest.mark.django_db
def test_token_cannot_reach_another_session_even_on_another_registration(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    other_registration: LTIRegistration,
    other_deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
) -> None:
    rotate_tool_key()
    _, token_a = _framed_session(client, registration, deployment, context)
    session_b, token_b = _framed_session(
        client,
        other_registration,
        other_deployment,
        None,
        return_url="https://other.example.test/dl/return",
    )
    payload = {"items": [{"type": "org", "id": str(listed_club.id)}]}

    # Token A aimed at session B by id: not found, and B is untouched.
    assert client.get(f"/api/v1/deep-links/{session_b.id}/", **{HEADER: token_a}).status_code == 404
    res = client.post(
        f"/api/v1/deep-links/{session_b.id}/respond/",
        payload,
        content_type="application/json",
        **{HEADER: token_a},
    )
    assert res.status_code == 404
    session_b.refresh_from_db()
    assert session_b.consumed_at is None

    # Each token signs only for its own registration.
    a = client.post(
        "/api/v1/deep-links/current/respond/",
        payload,
        content_type="application/json",
        **{HEADER: token_a},
    ).json()
    b = client.post(
        "/api/v1/deep-links/current/respond/",
        payload,
        content_type="application/json",
        **{HEADER: token_b},
    ).json()
    assert a["form_action"] == "https://lms.example.test/dl/return"
    assert b["form_action"] == "https://other.example.test/dl/return"
    assert jwt.decode(a["jwt"], options={"verify_signature": False})["iss"] == "engage-client"
    assert jwt.decode(b["jwt"], options={"verify_signature": False})["iss"] == "engage-client-2"


@pytest.mark.django_db
def test_picker_token_from_one_registration_is_refused_when_that_registration_is_disabled(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    _, raw = _framed_session(client, registration, deployment, context)
    LTIRegistration.objects.update(enabled=False)

    assert client.get("/api/v1/deep-links/current/", **{HEADER: raw}).status_code in (401, 403)


@pytest.mark.django_db
def test_session_callers_still_get_a_csrf_cookie_and_token_callers_do_not(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
) -> None:
    owner = User.objects.create_user(email="s@example.edu", display_name="S")
    session = DeepLinkSession.objects.create(
        user=owner,
        registration=registration,
        deployment=deployment,
        context=context,
        return_url="https://lms.example.test/dl/return",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    from test_deep_linking import _elevated_grant

    _elevated_grant(client, owner, context)
    res = client.get(f"/api/v1/deep-links/{session.id}/")
    assert res.status_code == 200
    assert settings.CSRF_COOKIE_NAME in res.cookies


@pytest.mark.django_db
def test_token_wins_over_an_engage_session_cookie_in_the_frame(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
) -> None:
    """Same-site deployments send the Lax session cookie into the iframe; the token still rules."""
    rotate_tool_key()
    session, raw = _framed_session(client, registration, deployment, context)
    browser_user = User.objects.create_user(email="browser@example.edu", display_name="Browser")
    client.force_login(browser_user)

    detail = client.get("/api/v1/deep-links/current/", **{HEADER: raw})
    assert detail.status_code == 200
    assert detail.json()["id"] == str(session.id)

    cands = client.get("/api/v1/deep-links/current/candidates/?type=org", **{HEADER: raw})
    assert cands.status_code == 200

    res = client.post(
        "/api/v1/deep-links/current/respond/",
        {"items": [{"type": "org", "id": str(listed_club.id)}]},
        content_type="application/json",
        **{HEADER: raw},
    )
    assert res.status_code == 200


@pytest.mark.django_db
def test_anonymous_callers_without_the_header_still_get_403(client: Client) -> None:
    """No header means no token challenge, so the 403 of session authentication is kept."""
    assert client.get("/api/v1/deep-links/current/").status_code == 403


@pytest.mark.django_db
def test_a_bad_token_with_a_session_cookie_is_still_401(client: Client) -> None:
    """A present but wrong token fails even if the browser is logged in."""
    client.force_login(User.objects.create_user(email="b@example.edu", display_name="B"))
    assert client.get("/api/v1/deep-links/current/", **{HEADER: "nope"}).status_code == 401


@pytest.mark.django_db
def test_framed_picker_treats_an_engage_staff_identity_as_an_ordinary_member(
    client: Client,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    listed_club: Organization,
    unlisted_club: Organization,
) -> None:
    """No OAuth step ran in the frame, so staff authority must not widen the candidates."""
    rotate_tool_key()
    staff = User.objects.create_user(
        email="staffer@example.edu", display_name="Staff", is_staff=True
    )
    LTIIdentity.objects.create(registration=registration, subject="staff-sub", user=staff)
    _, raw = _framed_session(client, registration, deployment, context, subject="staff-sub")

    cands = client.get("/api/v1/deep-links/current/candidates/?type=org", **{HEADER: raw})
    ids = [c["id"] for c in cands.json()["results"]]
    assert str(listed_club.id) in ids
    assert str(unlisted_club.id) not in ids

    res = client.post(
        "/api/v1/deep-links/current/respond/",
        {"items": [{"type": "org", "id": str(unlisted_club.id)}]},
        content_type="application/json",
        **{HEADER: raw},
    )
    assert res.status_code == 403
    staff.refresh_from_db()
    assert staff.is_staff is True  # the stored user is untouched
