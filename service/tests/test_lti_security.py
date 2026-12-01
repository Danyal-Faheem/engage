from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.template.loader import render_to_string
from django.test import Client
from django.utils import timezone

from engage.accounts.models import User
from engage.identity.models import LoginProvider
from engage.lti.models import (
    DeepLinkSession,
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
    grant_for_context,
    lms_course_url,
    load_launch_grant,
    validate_launch_claims,
)


@pytest.fixture
def registration(db):
    return LTIRegistration.objects.create(
        issuer="https://lms.example.test",
        client_id="engage-client",
        auth_login_url="https://lms.example.test/oidc/auth",
        auth_token_url="https://lms.example.test/oauth/token",
        platform_jwks_url="https://lms.example.test/.well-known/jwks.json",
    )


@pytest.fixture
def deployment(registration):
    return LTIDeployment.objects.create(registration=registration, deployment_id="deployment-1")


def _attempt(
    registration,
    *,
    state="state-1",
    nonce="nonce-1",
    binding="binding-1",
    expected_target="http://testserver/lti/launch/",
):
    return OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(binding),
        expected_target=expected_target,
        expires_at=timezone.now() + timedelta(minutes=5),
    )


def _claims(*, attempt, deployment, subject="subject-1", target=None):
    now = timezone.now().timestamp()
    return {
        "iss": attempt.registration.issuer,
        "aud": attempt.registration.client_id,
        "sub": subject,
        "nonce": "nonce-1" if attempt.state_hash == _digest("state-1") else "nonce-2",
        "iat": now - 1,
        "exp": now + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: deployment.deployment_id,
        LTI_RESOURCE_LINK_CLAIM: {"id": "resource-1"},
        LTI_TARGET_CLAIM: target or attempt.expected_target,
        LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
        LTI_CONTEXT_CLAIM: {
            "id": "context-1",
            "title": "Campus course",
            "type": ["CourseOffering"],
        },
        "name": "LTI Learner",
    }


@pytest.mark.django_db
def test_login_uses_exact_registration_and_hashes_transaction_secrets(
    client, settings, registration
):
    # Pin DEBUG: the cookie attributes asserted below are the DEBUG-on plain-http ones.
    settings.DEBUG = True
    response = client.get(
        "/lti/login/",
        {
            "iss": registration.issuer,
            "client_id": registration.client_id,
            "target_link_uri": "http://testserver/lti/launch/",
            "login_hint": "platform-user",
        },
    )

    assert response.status_code == 302
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query["prompt"] == ["none"]
    state = query["state"][0]
    nonce = query["nonce"][0]
    attempt = OIDCLoginAttempt.objects.get()
    assert attempt.state_hash == hashlib.sha256(state.encode()).hexdigest()
    assert attempt.state_hash != state
    assert attempt.nonce_hash == hashlib.sha256(nonce.encode()).hexdigest()
    assert attempt.nonce_hash != nonce
    cookie = response.cookies[CORRELATION_COOKIE]
    assert cookie["httponly"]
    assert not cookie["secure"]
    assert cookie["samesite"] == "Lax"


def _assert_correlation_cookie(cookie, expect_secure):
    """Assert the correlation cookie is HttpOnly and has the Secure or plain-http attributes."""
    assert cookie["httponly"]
    assert bool(cookie["secure"]) is expect_secure
    assert cookie["samesite"] == ("None" if expect_secure else "Lax")


# (DEBUG, https request, expect Secure). DEBUG off and https requests always get Secure;
# only DEBUG on plain http (local dev and e2e) is allowed the Lax, non-Secure fallback.
CORRELATION_COOKIE_CASES = [
    pytest.param(True, False, False, id="debug-plain-http"),
    pytest.param(False, False, True, id="production-plain-http"),
    pytest.param(True, True, True, id="debug-https"),
    pytest.param(False, True, True, id="production-https"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("debug", "https", "expect_secure"), CORRELATION_COOKIE_CASES)
def test_login_correlation_cookie_attributes_follow_debug_and_transport(
    client, settings, registration, debug, https, expect_secure
):
    settings.DEBUG = debug
    settings.ENGAGE_INSECURE_LOCAL = False
    scheme = "https" if https else "http"
    response = client.get(
        "/lti/login/",
        {
            "iss": registration.issuer,
            "client_id": registration.client_id,
            "target_link_uri": f"{scheme}://testserver/lti/launch/",
            "login_hint": "platform-user",
        },
        secure=https,
    )

    assert response.status_code == 302
    _assert_correlation_cookie(response.cookies[CORRELATION_COOKIE], expect_secure)


@pytest.mark.django_db
@pytest.mark.parametrize(("debug", "https", "expect_secure"), CORRELATION_COOKIE_CASES)
def test_launch_correlation_cookie_attributes_follow_debug_and_transport(
    client, monkeypatch, settings, registration, deployment, debug, https, expect_secure
):
    # The launch cookie is the one continue checks, and it is the one Linux WebKit dropped
    # when it was always Secure; the login cookie already used Lax over plain http.
    settings.DEBUG = debug
    settings.ENGAGE_INSECURE_LOCAL = False
    scheme = "https" if https else "http"
    attempt = _attempt(registration, expected_target=f"{scheme}://testserver/lti/launch/")
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"}, secure=https)

    assert response.status_code == 303
    _assert_correlation_cookie(response.cookies[CORRELATION_COOKIE], expect_secure)


@pytest.mark.django_db
@pytest.mark.parametrize(("https", "expect_secure"), [(False, False), (True, True)])
def test_login_and_launch_correlation_cookie_respect_insecure_local(
    client, monkeypatch, settings, registration, deployment, https, expect_secure
):
    """ENGAGE_INSECURE_LOCAL drops Secure over plain http when DEBUG=False, keeping it on https."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True
    scheme = "https" if https else "http"

    login_response = client.get(
        "/lti/login/",
        {
            "iss": registration.issuer,
            "client_id": registration.client_id,
            "target_link_uri": f"{scheme}://testserver/lti/launch/",
            "login_hint": "platform-user",
        },
        secure=https,
    )
    assert login_response.status_code == 302
    _assert_correlation_cookie(login_response.cookies[CORRELATION_COOKIE], expect_secure)

    attempt = _attempt(registration, expected_target=f"{scheme}://testserver/lti/launch/")
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )
    launch_response = client.post(
        "/lti/launch/", {"state": "state-1", "id_token": "opaque"}, secure=https
    )
    assert launch_response.status_code == 303
    _assert_correlation_cookie(launch_response.cookies[CORRELATION_COOKIE], expect_secure)


@pytest.mark.django_db
def test_login_rejects_cross_origin_target(client, registration):
    response = client.get(
        "/lti/login/",
        {
            "iss": registration.issuer,
            "client_id": registration.client_id,
            "target_link_uri": "https://attacker.example/steal",
        },
    )

    assert response.status_code == 400
    assert not OIDCLoginAttempt.objects.exists()


@pytest.mark.django_db
def test_launch_consumes_attempt_and_creates_identity_and_grant(
    client, monkeypatch, registration, deployment
):
    LTIRegistration.objects.create(
        issuer="https://unrelated.example.test",
        client_id="unrelated-client",
        auth_login_url="https://unrelated.example.test/oidc/auth",
        auth_token_url="https://unrelated.example.test/oauth/token",
        platform_jwks_url="https://unrelated.example.test/.well-known/jwks.json",
    )
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})

    assert response.status_code == 303
    assert response["Location"].startswith("/lti/continue/")
    assert response["Content-Security-Policy"] == f"frame-ancestors {registration.issuer}"
    assert "unrelated.example.test" not in response["Content-Security-Policy"]
    attempt.refresh_from_db()
    assert attempt.consumed_at is not None
    assert PendingLaunch.objects.count() == 1
    pending = PendingLaunch.objects.get()
    assert pending.subject == "subject-1"
    assert pending.context.context_id == "context-1"

    # Follow continuation
    continue_res = client.get(response["Location"])
    assert continue_res.status_code == 302
    assert continue_res["Location"] == f"/c/{pending.context.id}/"
    assert LTIIdentity.objects.count() == 1
    grant = LaunchGrant.objects.get()
    assert grant.user.lti_identities.get().subject == "subject-1"
    assert grant.recognized_roles == [f"{ROLE_PREFIX}Learner"]
    assert grant.context.context_id == "context-1"


@pytest.mark.django_db
def test_canvas_launch_persists_and_refreshes_validated_course_id(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    """lms_course_id is populated when initially empty, then never overwritten on conflict."""
    import logging

    registration.platform_family = "canvas"
    registration.save(update_fields=["platform_family"])
    client.cookies[CORRELATION_COOKIE] = "binding-1"

    # Launch 1: no canvas_course_id yet -> lms_course_id stays empty
    attempt_0 = _attempt(registration, state="state-0", nonce="nonce-2")
    claims_0 = _claims(attempt=attempt_0, deployment=deployment)
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims_0,
    )
    res_0 = client.post("/lti/launch/", {"state": "state-0", "id_token": "opaque"})
    assert res_0.status_code == 303
    context = LTIContext.objects.get(deployment=deployment, context_id="context-1")
    assert context.lms_course_id == ""

    # Launch 2: fills previously empty lms_course_id
    first_attempt = _attempt(registration)
    first_claims = _claims(attempt=first_attempt, deployment=deployment)
    first_claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "42"}
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: first_claims,
    )
    first_response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert first_response.status_code == 303
    context.refresh_from_db()
    assert context.lms_course_id == "42"

    # Launch 3: conflicting canvas_course_id must NOT overwrite bound lms_course_id
    second_attempt = _attempt(registration, state="state-2", nonce="nonce-2")
    second_claims = _claims(attempt=second_attempt, deployment=deployment)
    second_claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "43"}
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: second_claims,
    )
    with caplog.at_level(logging.WARNING, logger="engage.lti.views"):
        second_response = client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"})

    assert second_response.status_code == 303
    context.refresh_from_db()
    assert context.lms_course_id == "42"
    assert any(
        "Ignoring conflicting lms_course_id" in rec.message and str(context.pk) in rec.message
        for rec in caplog.records
    )


@pytest.mark.django_db
def test_launch_grant_stores_session_digest_and_still_loads(
    client, monkeypatch, registration, deployment
):
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )
    launch_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert launch_res.status_code == 303
    continue_res = client.get(launch_res["Location"])
    assert continue_res.status_code == 302

    raw_session_key = client.session.session_key
    grant = LaunchGrant.objects.get()
    assert grant.session_key == hashlib.sha256(raw_session_key.encode()).hexdigest()
    assert grant.session_key != raw_session_key
    assert load_launch_grant(client.get("/").wsgi_request, require_elevated=False).pk == grant.pk


@pytest.mark.django_db
def test_replay_is_rejected_after_atomic_consumption(client, monkeypatch, registration, deployment):
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )
    payload = {"state": "state-1", "id_token": "opaque"}

    assert client.post("/lti/launch/", payload).status_code == 303
    assert client.post("/lti/launch/", payload).status_code == 400
    assert PendingLaunch.objects.count() == 1


@pytest.mark.django_db
def test_wrong_browser_binding_is_rejected_without_consuming(
    client, monkeypatch, registration, deployment
):
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "wrong-binding"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})

    assert response.status_code == 400
    attempt.refresh_from_db()
    assert attempt.consumed_at is None
    assert not LaunchGrant.objects.exists()


@pytest.mark.django_db
def test_account_switch_revokes_previous_session_grant(
    client, monkeypatch, registration, deployment
):
    first = _attempt(registration, state="state-1", nonce="nonce-1", binding="binding-1")
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = [
        _claims(attempt=first, deployment=deployment, subject="subject-1"),
    ]
    second = _attempt(registration, state="state-2", nonce="nonce-2", binding="binding-2")
    claims.append(_claims(attempt=second, deployment=deployment, subject="subject-2"))
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch", lambda request, configured: claims.pop(0)
    )

    res1 = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert res1.status_code == 303
    assert client.get(res1["Location"]).status_code == 302
    first_grant = LaunchGrant.objects.get()
    client.cookies[CORRELATION_COOKIE] = "binding-2"
    res2 = client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"})
    assert res2.status_code == 303
    assert client.get(res2["Location"]).status_code == 302
    first_grant.refresh_from_db()
    assert first_grant.revoked_at is not None
    assert LaunchGrant.objects.filter(revoked_at__isnull=True).count() == 1


@pytest.mark.django_db
def test_second_registration_with_staff_email_gets_separate_non_staff_user(client, monkeypatch):
    staff = User.objects.create_user(email="staff@campus.edu", is_staff=True)
    other = LTIRegistration.objects.create(
        issuer="https://other-lms.example.test",
        client_id="other-client",
        auth_login_url="https://other-lms.example.test/oidc/auth",
        auth_token_url="https://other-lms.example.test/oauth/token",
        platform_jwks_url="https://other-lms.example.test/jwks",
    )
    other_deployment = LTIDeployment.objects.create(registration=other, deployment_id="dep-2")
    attempt = _attempt(other, state="state-2", nonce="nonce-2", binding="binding-2")
    claims = _claims(attempt=attempt, deployment=other_deployment, subject="subject-2")
    claims["email"] = "staff@campus.edu"
    client.cookies[CORRELATION_COOKIE] = "binding-2"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch", lambda request, configured: claims
    )

    response = client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"})

    assert response.status_code == 303
    assert client.get(response["Location"]).status_code == 302
    user = LTIIdentity.objects.get(registration=other, subject="subject-2").user
    assert user.pk != staff.pk
    assert not user.is_staff
    assert user.email is None
    staff.refresh_from_db()
    assert staff.is_staff
    assert staff.email == "staff@campus.edu"


@pytest.mark.django_db
def test_relaunch_never_writes_lms_email_onto_existing_user(
    client, monkeypatch, registration, deployment
):
    first = _attempt(registration, state="state-1", nonce="nonce-1", binding="binding-1")
    second = _attempt(registration, state="state-2", nonce="nonce-2", binding="binding-2")
    claims = [_claims(attempt=first, deployment=deployment)]
    claims.append(_claims(attempt=second, deployment=deployment))
    claims[1]["email"] = "learner@campus.edu"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch", lambda request, configured: claims.pop(0)
    )

    client.cookies[CORRELATION_COOKIE] = "binding-1"
    r1 = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert r1.status_code == 303
    assert client.get(r1["Location"]).status_code == 302

    client.cookies[CORRELATION_COOKIE] = "binding-2"
    r2 = client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"})
    assert r2.status_code == 303
    assert client.get(r2["Location"]).status_code == 302

    user = LTIIdentity.objects.get().user
    assert user.email is None


@pytest.mark.django_db
def test_two_pending_tabs_keep_independent_browser_bindings(client, registration):
    args = {
        "iss": registration.issuer,
        "client_id": registration.client_id,
        "target_link_uri": "http://testserver/lti/launch/",
    }
    first = client.get("/lti/login/", args)
    second = client.get("/lti/login/", args)

    assert first.status_code == second.status_code == 302
    assert len(OIDCLoginAttempt.objects.all()) == 2
    cookie = second.cookies[CORRELATION_COOKIE].value
    assert "," in cookie
    assert len(cookie.split(",")) == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    "change",
    [
        lambda claims: claims.update(aud="wrong-client"),
        lambda claims: claims.update(azp="wrong-client"),
        lambda claims: claims.update(exp=0),
        lambda claims: claims.update(**{LTI_VERSION_CLAIM: "1.2.0"}),
        lambda claims: claims.update(**{LTI_MESSAGE_TYPE_CLAIM: "LtiDeepLinkingRequest"}),
        lambda claims: claims.pop(LTI_RESOURCE_LINK_CLAIM),
        lambda claims: claims.update(**{LTI_TARGET_CLAIM: "http://testserver/other/"}),
        lambda claims: claims.update(nonce="wrong-nonce"),
    ],
)
def test_launch_claim_validation_rejects_protocol_mismatches(registration, deployment, change):
    attempt = _attempt(registration)
    claims = _claims(attempt=attempt, deployment=deployment)
    change(claims)

    with pytest.raises(LTIValidationError):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_resolve_registration_empty_client_id(registration):
    from engage.lti.services import RegistrationNotFound, resolve_registration

    # 1. Matches single enabled candidate when client_id is empty
    resolved = resolve_registration(registration.issuer, "")
    assert resolved == registration

    # 2. Raises RegistrationNotFound if disabled
    registration.enabled = False
    registration.save(update_fields=["enabled"])
    with pytest.raises(RegistrationNotFound):
        resolve_registration(registration.issuer, "")

    registration.enabled = True
    registration.save(update_fields=["enabled"])

    # 3. Raises RegistrationNotFound if multiple enabled candidates exist
    LTIRegistration.objects.create(
        issuer=registration.issuer,
        client_id="second-client",
        auth_login_url=registration.auth_login_url,
        auth_token_url=registration.auth_token_url,
        platform_jwks_url=registration.platform_jwks_url,
        enabled=True,
    )
    with pytest.raises(RegistrationNotFound):
        resolve_registration(registration.issuer, "")


@pytest.mark.django_db
def test_role_normalization_and_elevated_roles(registration, deployment):
    from engage.lti.services import (
        ELEVATED_ROLES,
        TEACHING_ASSISTANT_ROLES,
        has_elevated_role,
        normalize_role,
    )

    # Canvas sub-role normalization
    canvas_ta = (
        "http://purl.imsglobal.org/vocab/lis/v2/membership/TeachingAssistant#TeachingAssistant"
    )
    assert normalize_role(canvas_ta) == f"{ROLE_PREFIX}TeachingAssistant"
    assert f"{ROLE_PREFIX}TeachingAssistant" in TEACHING_ASSISTANT_ROLES
    assert f"{ROLE_PREFIX}TeachingAssistant" in ELEVATED_ROLES

    # Simple name normalization
    assert normalize_role("Instructor") == f"{ROLE_PREFIX}Instructor"
    assert normalize_role("Learner") == f"{ROLE_PREFIX}Learner"
    assert normalize_role("TeachingAssistant") == f"{ROLE_PREFIX}TeachingAssistant"

    # has_elevated_role checks
    grant_ta = LaunchGrant(recognized_roles=[f"{ROLE_PREFIX}TeachingAssistant"])
    assert has_elevated_role(grant_ta) is True

    grant_inst = LaunchGrant(recognized_roles=[f"{ROLE_PREFIX}Instructor"])
    assert has_elevated_role(grant_inst) is True

    grant_learner = LaunchGrant(recognized_roles=[f"{ROLE_PREFIX}Learner"])
    assert has_elevated_role(grant_learner) is False


@pytest.mark.django_db
def test_validate_launch_claims_resilient_context_type(registration, deployment):
    attempt = _attempt(registration)

    # String context.type
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CONTEXT_CLAIM]["type"] = "CourseOffering"
    validated = validate_launch_claims(claims, registration, attempt)
    assert validated.context_type == ("CourseOffering",)

    # List context.type
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CONTEXT_CLAIM]["type"] = ["CourseOffering", "Group"]
    validated = validate_launch_claims(claims, registration, attempt)
    assert validated.context_type == ("CourseOffering", "Group")

    # None context.type
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CONTEXT_CLAIM]["type"] = None
    validated = validate_launch_claims(claims, registration, attempt)
    assert validated.context_type == ()

    # Missing context.type
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CONTEXT_CLAIM].pop("type", None)
    validated = validate_launch_claims(claims, registration, attempt)
    assert validated.context_type == ()


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/admin/login/", "/api/v1/", "/"])
def test_non_lti_responses_forbid_framing(client, path):
    response = client.get(path)

    assert response["Content-Security-Policy"] == "frame-ancestors 'none'"
    assert response["X-Frame-Options"] == "DENY"


@pytest.mark.django_db
def test_lti_login_frames_only_static_and_current_registration_origins(
    client, settings, registration
):
    LTIRegistration.objects.create(
        issuer="https://unrelated.example.test",
        client_id="unrelated-client",
        auth_login_url="https://unrelated.example.test/oidc/auth",
        auth_token_url="https://unrelated.example.test/oauth/token",
        platform_jwks_url="https://unrelated.example.test/.well-known/jwks.json",
    )
    settings.LTI_FRAME_ANCESTORS = [
        " https://Custom-LMS.edu:443/course;session=1 ",
        "https://custom-lms.edu/another-path",
        "https://bad.example;invalid/path",
        "not an origin",
    ]
    args = {
        "iss": registration.issuer,
        "client_id": registration.client_id,
        "target_link_uri": "http://testserver/lti/launch/",
    }

    response = client.get("/lti/login/", args)
    assert response.status_code == 302
    assert response["Content-Security-Policy"] == (
        f"frame-ancestors https://custom-lms.edu {registration.issuer}"
    )
    assert "unrelated.example.test" not in response["Content-Security-Policy"]

    registration.enabled = False
    registration.save(update_fields=["enabled"])
    response = client.get("/lti/login/", args)
    assert response.status_code == 400
    assert response["Content-Security-Policy"] == "frame-ancestors 'none'"


@pytest.mark.django_db
def test_launch_split_return_origin_is_in_frame_ancestors(client, monkeypatch, settings):
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    settings.LTI_FRAME_ANCESTORS = ["https://custom-lms.edu/"]
    registration = LTIRegistration.objects.create(
        issuer="https://school.edu",
        client_id="canvas-split-client",
        auth_login_url="https://school.edu/oidc/auth",
        auth_token_url="https://school.edu/oauth/token",
        platform_jwks_url="https://school.edu/.well-known/jwks.json",
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="canvas-1")
    LTIRegistration.objects.create(
        issuer="https://unrelated.example.test",
        client_id="unrelated-client",
        auth_login_url="https://unrelated.example.test/oidc/auth",
        auth_token_url="https://unrelated.example.test/oauth/token",
        platform_jwks_url="https://unrelated.example.test/.well-known/jwks.json",
    )
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LAUNCH_PRESENTATION_CLAIM] = {
        "document_target": "window",
        "return_url": "https://canvas.school.edu/courses/1",
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})

    assert response.status_code == 303
    assert response["Content-Security-Policy"] == (
        "frame-ancestors https://custom-lms.edu https://school.edu https://canvas.school.edu"
    )
    assert "unrelated.example.test" not in response["Content-Security-Policy"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "return_url",
    [
        "http://lms.example.test/courses/1",
        "https://unrelated.example.test/courses/1",
    ],
)
def test_launch_does_not_add_unsafe_return_origin_to_frame_ancestors(
    client, monkeypatch, settings, registration, deployment, return_url
):
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    settings.LTI_FRAME_ANCESTORS = []
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LAUNCH_PRESENTATION_CLAIM] = {"return_url": return_url}
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})

    assert response.status_code == 303
    assert response["Content-Security-Policy"] == f"frame-ancestors {registration.issuer}"
    parsed_return_url = urlsplit(return_url)
    assert (
        f"{parsed_return_url.scheme}://{parsed_return_url.netloc}"
        not in response["Content-Security-Policy"]
    )


@pytest.mark.django_db
def test_launch_adds_deep_link_return_origin_to_frame_ancestors(
    client, monkeypatch, settings, registration, deployment
):
    from engage.lti.services import (
        DEEP_LINKING_REQUEST_MESSAGE,
        DEEP_LINKING_SETTINGS_CLAIM,
    )

    settings.LTI_FRAME_ANCESTORS = []
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_MESSAGE_TYPE_CLAIM] = DEEP_LINKING_REQUEST_MESSAGE
    claims[LTI_ROLES_CLAIM] = [f"{ROLE_PREFIX}Instructor"]
    claims[DEEP_LINKING_SETTINGS_CLAIM] = {
        "deep_link_return_url": "https://canvas.lms.example.test/deep-link/return",
        "accept_types": ["ltiResourceLink"],
        "accept_presentation_document_targets": ["window"],
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})

    assert response.status_code == 303
    assert response["Content-Security-Policy"] == (
        f"frame-ancestors {registration.issuer} https://canvas.lms.example.test"
    )


@pytest.mark.django_db
def test_invalid_launch_disallows_framing_even_when_registrations_exist(
    client, settings, registration
):
    settings.LTI_FRAME_ANCESTORS = ["https://static.example.test"]
    LTIRegistration.objects.create(
        issuer="https://other-lms.example.test",
        client_id="other-client",
        auth_login_url="https://other-lms.example.test/oidc/auth",
        auth_token_url="https://other-lms.example.test/oauth/token",
        platform_jwks_url="https://other-lms.example.test/.well-known/jwks.json",
    )

    response = client.post("/lti/launch/", {"state": "missing", "id_token": "opaque"})

    assert response.status_code == 400
    assert response["Content-Security-Policy"] == "frame-ancestors 'none'"


@pytest.mark.django_db
def test_continue_view_rejects_correlation_cookie_mismatch(client, registration, deployment):
    token = "test-token"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("expected-correlation"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = "different-correlation"
    response = client.get(f"/lti/continue/{token}/")
    assert response.status_code == 400
    assert b"Security check failed: correlation verification failed." in response.content


@pytest.mark.django_db
def test_continue_view_rejects_missing_correlation(client, registration, deployment):
    token = "test-token-missing"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("expected-correlation"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies.clear()
    response = client.get(f"/lti/continue/{token}/")
    assert response.status_code == 400
    assert b"Security check failed: correlation verification failed." in response.content


@pytest.mark.django_db
def test_continue_view_accepts_correlation_query_param_when_cookie_absent(
    client, registration, deployment
):
    token = "test-token-param"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("query-corr"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies.clear()
    response = client.get(f"/lti/continue/{token}/?c=query-corr")
    assert response.status_code == 302
    assert response["Location"] == "/"


@pytest.mark.django_db
def test_continue_view_accepts_correlation_query_param_when_stale_cookie_present(
    client, registration, deployment
):
    token = "test-token-param-stale-cookie"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("fresh-query-corr"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    # Stale correlation cookie from an earlier launch
    client.cookies[CORRELATION_COOKIE] = "stale-expired-correlation-token"
    response = client.get(f"/lti/continue/{token}/?c=fresh-query-corr")
    assert response.status_code == 302
    assert response["Location"] == "/"


@pytest.mark.django_db
def test_continue_view_rejects_when_both_stale_cookie_and_wrong_param_present(
    client, registration, deployment
):
    token = "test-token-both-invalid"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("expected-correlation"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = "stale-expired-correlation-token"
    response = client.get(f"/lti/continue/{token}/?c=wrong-query-corr")
    assert response.status_code == 400
    assert b"Security check failed: correlation verification failed." in response.content


@pytest.mark.django_db
def test_continue_view_accepts_valid_cookie_when_stale_param_present(
    client, registration, deployment
):
    token = "test-token-cookie-valid-param-stale"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("valid-cookie-corr"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = "valid-cookie-corr"
    response = client.get(f"/lti/continue/{token}/?c=stale-or-wrong-param")
    assert response.status_code == 302
    assert response["Location"] == "/"


@pytest.mark.django_db
def test_launch_view_iframe_target_includes_correlation_param(
    client, monkeypatch, registration, deployment
):
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment)
    claims["https://purl.imsglobal.org/spec/lti/claim/launch_presentation"] = {
        "document_target": "iframe"
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    response = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert response.status_code == 200
    assert "lti/launch_landing.html" in [t.name for t in response.templates]
    continue_url = response.context["continue_url"]
    assert "?c=" in continue_url


def test_launch_landing_opens_continue_url_once() -> None:
    """Auto-open must not pass window features, or a successful open looks blocked."""
    html = render_to_string("lti/launch_landing.html", {"continue_url": "/lti/continue/t/?c=x"})
    # With a window-features argument window.open always returns null, so the link would stay
    # visible after a successful open and a second, single-use request could be made.
    assert re.search(r'window\.open\("[^"]+", "_blank"\);', html)
    assert re.search(r'<p id="opened-note"[^>]* hidden>', html)
    assert 'link.addEventListener("click", markOpened);' in html
    assert 'link.addEventListener("auxclick", function(event) {' in html
    assert "if (event.button === 1) {" in html
    assert re.search(r'<p id="relaunch-hint"[^>]* hidden>', html)
    assert "Closed the tab? Launch again from your course." in html


@pytest.mark.django_db
def test_continue_view_deactivated_lti_user_returns_403(client, registration, deployment):
    user = User.objects.create_user(email=None, display_name="Inactive Learner", is_active=False)
    LTIIdentity.objects.create(
        registration=registration,
        subject="subject-inactive",
        user=user,
    )
    token = "token-inactive"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("corr-token"),
        registration=registration,
        deployment=deployment,
        subject="subject-inactive",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = "corr-token"
    response = client.get(f"/lti/continue/{token}/")
    assert response.status_code == 403
    assert b"Your user account has been deactivated." in response.content


@pytest.mark.django_db
def test_continue_view_deactivated_session_user_with_login_provider_returns_403(
    client, registration, deployment, monkeypatch
):
    from engage.identity.models import LoginProvider

    monkeypatch.setenv("TEST_SECRET_ENV", "oauth-secret")
    provider = LoginProvider.objects.create(
        name="Test Provider",
        kind="openedx",
        base_url="https://lms.test",
        client_id="test-client-id",
        client_secret_env="TEST_SECRET_ENV",
        enabled=True,
    )
    registration.login_provider = provider
    registration.save(update_fields=["login_provider"])

    deactivated_user = User.objects.create_user(
        email="inactive@example.edu",
        display_name="Deactivated User",
        is_active=False,
    )
    LTIIdentity.objects.create(
        registration=registration,
        subject="subject-session-inactive",
        user=deactivated_user,
    )
    token = "token-session-inactive"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("corr-token-session"),
        registration=registration,
        deployment=deployment,
        subject="subject-session-inactive",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.force_login(deactivated_user)
    monkeypatch.setattr(
        "django.contrib.auth.backends.ModelBackend.user_can_authenticate",
        lambda self, user: True,
    )
    client.cookies[CORRELATION_COOKIE] = "corr-token-session"
    response = client.get(f"/lti/continue/{token}/")
    assert response.status_code == 403
    assert b"Your account has been deactivated." in response.content
    assert LaunchGrant.objects.filter(user=deactivated_user).count() == 0
    pending_record = PendingLaunch.objects.get(token_hash=_digest(token))
    assert pending_record.consumed_at is None


@pytest.mark.django_db
def test_continue_view_atomic_consumption_prevents_token_reuse(
    client, registration, deployment, monkeypatch
):
    from engage.identity.models import LoginProvider

    monkeypatch.setenv("TEST_SECRET_ENV", "oauth-secret")
    provider = LoginProvider.objects.create(
        name="Test Provider",
        kind="openedx",
        enabled=True,
        base_url="https://lms.example.test",
        client_id="oauth-client",
        client_secret_env="TEST_SECRET_ENV",
    )
    registration.login_provider = provider
    registration.save(update_fields=["login_provider"])

    token = "reuse-token"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest("corr"),
        registration=registration,
        deployment=deployment,
        subject="subject-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = "corr"

    first_res = client.get(f"/lti/continue/{token}/")
    assert first_res.status_code == 302
    assert "https://lms.example.test/oauth2/authorize" in first_res["Location"]

    second_res = client.get(f"/lti/continue/{token}/")
    assert second_res.status_code == 400
    assert b"Launch link is invalid, expired, or already used" in second_res.content


@pytest.mark.django_db
def test_grant_for_context_requires_authenticated_user(client, registration, deployment):
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    factory = RequestFactory()
    anon_req = factory.get("/")
    anon_req.user = AnonymousUser()

    assert grant_for_context(anon_req, "00000000-0000-0000-0000-000000000000") is None


@pytest.mark.django_db
def test_e2e_plain_http_launch_to_oauth_callback_under_insecure_local(
    client, monkeypatch, settings
):
    """Plain HTTP login -> launch -> continue -> OAuth callback works end to end."""
    from engage.identity.adapters.base import Profile
    from engage.identity.models import LoginProvider
    from engage.lti.models import LTIContext
    from engage.lti.services import LTI_EXT_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    monkeypatch.setenv("E2E_OAUTH_SECRET", "e2e-oauth-secret")

    provider = LoginProvider.objects.create(
        name="Plain HTTP LMS",
        kind="openedx",
        base_url="http://lms.example.test",
        client_id="oauth-client",
        client_secret_env="E2E_OAUTH_SECRET",
        enabled=True,
    )
    reg = LTIRegistration.objects.create(
        issuer="http://lms.example.test",
        client_id="engage-client",
        auth_login_url="http://lms.example.test/oidc/auth",
        auth_token_url="http://lms.example.test/oauth/token",
        platform_jwks_url="http://lms.example.test/.well-known/jwks.json",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="deployment-1")

    login_res = client.get(
        "/lti/login/",
        {
            "iss": reg.issuer,
            "client_id": reg.client_id,
            "target_link_uri": "http://testserver/lti/launch/",
            "login_hint": "platform-user",
        },
        secure=False,
    )
    assert login_res.status_code == 302
    _assert_correlation_cookie(login_res.cookies[CORRELATION_COOKIE], False)
    login_query = parse_qs(urlsplit(login_res["Location"]).query)
    oidc_state = login_query["state"][0]
    oidc_nonce = login_query["nonce"][0]

    attempt = OIDCLoginAttempt.objects.get(state_hash=_digest(oidc_state))
    claims = _claims(attempt=attempt, deployment=dep, subject="e2e-subject-1")
    claims["nonce"] = oidc_nonce
    # Open edX sends the username only with PII sharing on; it lets the binding verify.
    claims[LTI_EXT_CLAIM] = {"user_username": "e2e_learner"}
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    launch_res = client.post(
        "/lti/launch/",
        {"state": oidc_state, "id_token": "opaque"},
        secure=False,
    )
    assert launch_res.status_code == 303
    assert launch_res["Location"].startswith("/lti/continue/")
    _assert_correlation_cookie(launch_res.cookies[CORRELATION_COOKIE], False)

    continue_res = client.get(launch_res["Location"], secure=False)
    assert continue_res.status_code == 302
    assert continue_res["Location"].startswith("http://lms.example.test/oauth2/authorize")
    assert settings.SESSION_COOKIE_NAME in continue_res.cookies
    assert not continue_res.cookies[settings.SESSION_COOKIE_NAME]["secure"]
    oauth_state = parse_qs(urlsplit(continue_res["Location"]).query)["state"][0]

    class _StubAdapter:
        def exchange(self, code: str, code_verifier: str, redirect_uri: str) -> Profile:
            return Profile(
                external_user_id="ext-e2e-1",
                username="e2e_learner",
                email="e2e.learner@example.test",
                name="E2E Learner",
            )

    monkeypatch.setattr("engage.identity.views.get_adapter", lambda p: _StubAdapter())

    callback_res = client.get(
        f"/auth/callback/{provider.id}/",
        {"code": "auth-code", "state": oauth_state},
        secure=False,
    )
    context = LTIContext.objects.get(deployment=dep, context_id="context-1")
    assert callback_res.status_code == 302
    assert callback_res["Location"] == f"/c/{context.id}/"
    assert LTIIdentity.objects.filter(registration=reg, subject="e2e-subject-1").exists()
    assert LaunchGrant.objects.filter(context=context, revoked_at__isnull=True).exists()


@pytest.mark.django_db
def test_launch_presentation_return_url_persisted_and_exposed_in_auth_me(
    client, monkeypatch, registration, deployment, settings
):
    """Valid same-origin launch_presentation.return_url flows into Grant and /api/v1/auth/me/."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    settings.SESSION_COOKIE_SECURE = False

    expected_return_url = "https://lms.example.test/mod/lti/return.php?course=2&id=1"
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment, subject="subject-return-ok")
    claims[LAUNCH_PRESENTATION_CLAIM] = {
        "document_target": "window",
        "return_url": expected_return_url,
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    launch_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert launch_res.status_code == 303
    pending = PendingLaunch.objects.get(subject="subject-return-ok")
    assert pending.return_url == expected_return_url

    continue_res = client.get(launch_res["Location"])
    assert continue_res.status_code == 302

    grant = LaunchGrant.objects.get(registration=registration, revoked_at__isnull=True)
    assert grant.return_url == expected_return_url

    me_res = client.get("/api/v1/auth/me/")
    assert me_res.status_code == 200
    assert me_res.json()["contexts"][0]["return_url"] == expected_return_url


@pytest.mark.parametrize(
    ("platform_family", "issuer", "context_id", "expected"),
    [
        (
            "openedx",
            "https://lms.example.test",
            "course-v1:Engage+ENG101+Demo",
            "https://lms.example.test/courses/course-v1:Engage+ENG101+Demo/courseware/",
        ),
        (
            "openedx",
            "https://lms.example.test/",
            "org/course/run",
            "https://lms.example.test/courses/org/course/run/courseware/",
        ),
        ("moodle", "https://lms.example.test", "course-v1:Engage+ENG101+Demo", ""),
        ("canvas", "https://lms.example.test", "course-v1:Engage+ENG101+Demo", ""),
        ("openedx", "https://lms.example.test", "opaque-context-id", ""),
        ("openedx", "https://lms.example.test", "course-v1:Engage+ENG101+Demo/../admin", ""),
        # Dot segments climb out of /courses/ in the courseware URL. Only the dot-segment rule
        # rejects this key: the three plain segments would pass the old pattern.
        ("openedx", "https://lms.example.test", "edX/../Demo", ""),
        ("openedx", "https://lms.example.test", "edX/./Demo", ""),
        (
            "openedx",
            "https://lms.example.test",
            "course-v1:Engage+Demo.X+2024",
            "https://lms.example.test/courses/course-v1:Engage+Demo.X+2024/courseware/",
        ),
        ("openedx", "https://lms.example.test", "course-v1:Engage+ENG101+Demo?x=1", ""),
        ("openedx", "http://lms.example.test", "course-v1:Engage+ENG101+Demo", ""),
    ],
)
def test_lms_course_url_only_for_openedx_course_keys(
    registration, settings, platform_family, issuer, context_id, expected
):
    """The courseware fallback needs an Open edX registration, a course key and an https origin."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    registration.platform_family = platform_family
    registration.issuer = issuer
    assert lms_course_url(registration, context_id) == expected


@pytest.mark.django_db
def test_lms_course_url_accepts_openedx_login_provider_link(registration, settings):
    """Tutor links the registration to an openedx provider and leaves platform_family blank."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    registration.login_provider = LoginProvider.objects.create(
        name="Open edX",
        kind="openedx",
        base_url="https://lms.example.test",
        client_id="engage-oauth",
        client_secret_env="ENGAGE_OAUTH_OPENEDX_SECRET",
        enabled=True,
    )
    registration.save(update_fields=["login_provider"])
    assert registration.platform_family == ""
    assert lms_course_url(registration, "course-v1:Engage+ENG101+Demo") == (
        "https://lms.example.test/courses/course-v1:Engage+ENG101+Demo/courseware/"
    )


@pytest.mark.django_db
def test_openedx_launch_without_return_url_links_back_to_courseware(
    client, monkeypatch, registration, deployment, settings
):
    """An Open edX new-window launch with no return_url exposes the courseware URL in auth/me."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    settings.SESSION_COOKIE_SECURE = False
    registration.platform_family = "openedx"
    registration.save(update_fields=["platform_family"])

    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment, subject="subject-openedx-back")
    claims[LTI_CONTEXT_CLAIM]["id"] = "course-v1:Engage+ENG101+Demo"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    launch_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert launch_res.status_code == 303
    assert client.get(launch_res["Location"]).status_code == 302

    me_res = client.get("/api/v1/auth/me/")
    assert me_res.status_code == 200
    assert me_res.json()["contexts"][0]["return_url"] == (
        "https://lms.example.test/courses/course-v1:Engage+ENG101+Demo/courseware/"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_return_url",
    [
        "https://evil.example.net/return",
        "https://evil-lms.example.test/return",
        "javascript:alert(1)",
        "http://lms.example.test/return",
        "https://user:pass@lms.example.test/return",
    ],
)
def test_launch_presentation_disallowed_return_url_cleared_without_failing_launch(
    client, monkeypatch, registration, deployment, settings, bad_return_url
):
    """Disallowed return_url values do not fail the launch and expose None in /api/v1/auth/me/."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False
    settings.SESSION_COOKIE_SECURE = False

    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment, subject="subject-return-bad")
    claims[LAUNCH_PRESENTATION_CLAIM] = {
        "document_target": "window",
        "return_url": bad_return_url,
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    launch_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert launch_res.status_code == 303
    pending = PendingLaunch.objects.get(subject="subject-return-bad")
    assert pending.return_url == ""

    continue_res = client.get(launch_res["Location"])
    assert continue_res.status_code == 302

    grant = LaunchGrant.objects.get(registration=registration, revoked_at__isnull=True)
    assert grant.return_url == ""

    me_res = client.get("/api/v1/auth/me/")
    assert me_res.status_code == 200
    assert me_res.json()["contexts"][0]["return_url"] is None


@pytest.mark.django_db
def test_launch_presentation_http_return_url_allowed_under_insecure_local(
    client, monkeypatch, settings
):
    """Plain HTTP return_url on matching origin is kept when ENGAGE_INSECURE_LOCAL is enabled."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True
    settings.SESSION_COOKIE_SECURE = False

    reg = LTIRegistration.objects.create(
        issuer="http://localhost:8100",
        client_id="moodle-client",
        auth_login_url="http://localhost:8100/mod/lti/auth.php",
        auth_token_url="http://localhost:8100/mod/lti/token.php",
        platform_jwks_url="http://localhost:8100/mod/lti/certs.php",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-local")
    attempt = _attempt(reg)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    local_return_url = "http://localhost:8100/mod/lti/return.php?course=2"
    claims = _claims(attempt=attempt, deployment=dep, subject="subject-http-local")
    claims[LAUNCH_PRESENTATION_CLAIM] = {
        "document_target": "window",
        "return_url": local_return_url,
    }
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    launch_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert launch_res.status_code == 303
    continue_res = client.get(launch_res["Location"])
    assert continue_res.status_code == 302

    me_res = client.get("/api/v1/auth/me/")
    assert me_res.status_code == 200
    assert me_res.json()["contexts"][0]["return_url"] == local_return_url


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_return_url",
    [
        "https://evil.com\\.lms.example.test/x",
        "https://evil.com@lms.example.test/x",
        "https://lms.example.test/re turn",
        "https://lms.example.test/return\x00",
        "https://lms.example.test/return\x7f",
        "https://lms.example.test/return\n",
        " https://lms.example.test/return",
        "https://lms.example.test:0/return",
        "https://lms.example.test:8443/return",
        "https://evil<script>.lms.example.test/return",
    ],
)
def test_extract_safe_return_url_rejects_malformed_and_bypass_urls(
    registration: LTIRegistration, bad_return_url: str
) -> None:
    """Reject backslash, userinfo, control/space, invalid port, and invalid host URLs."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM, _extract_safe_return_url

    claims = {LAUNCH_PRESENTATION_CLAIM: {"return_url": bad_return_url}}
    assert _extract_safe_return_url(claims, registration) == ""


@pytest.mark.django_db
def test_extract_safe_return_url_rejects_https_to_http_downgrade_even_when_insecure_local(
    registration: LTIRegistration, settings
) -> None:
    """An https issuer never accepts an http return_url, even with ENGAGE_INSECURE_LOCAL/DEBUG."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM, _extract_safe_return_url

    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    claims = {LAUNCH_PRESENTATION_CLAIM: {"return_url": "http://lms.example.test/return"}}
    assert _extract_safe_return_url(claims, registration) == ""


@pytest.mark.django_db
def test_extract_safe_return_url_port_normalization_ip_literal_and_subpath(settings) -> None:
    """Verify port normalization, exact IP-literal matching, and issuer path prefix checks."""
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM, _extract_safe_return_url

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False

    # Explicit :443 matches implicit 443 on https issuer
    https_reg = LTIRegistration(issuer="https://lms.example.test")
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "https://lms.example.test:443/return"}},
            https_reg,
        )
        == "https://lms.example.test:443/return"
    )

    # IP-literal issuer requires exact host match (no subdomain/suffix match)
    ip_reg = LTIRegistration(issuer="https://192.0.2.10")
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "https://192.0.2.10/return"}},
            ip_reg,
        )
        == "https://192.0.2.10/return"
    )
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "https://evil.192.0.2.10/return"}},
            ip_reg,
        )
        == ""
    )

    # Subdirectory issuer enforces path prefix on exact-host match
    subpath_reg = LTIRegistration(issuer="https://lms.example.edu/siteA")
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "https://lms.example.edu/siteA/return"}},
            subpath_reg,
        )
        == "https://lms.example.edu/siteA/return"
    )
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "https://lms.example.edu/siteB/return"}},
            subpath_reg,
        )
        == ""
    )
    assert (
        _extract_safe_return_url(
            {
                LAUNCH_PRESENTATION_CLAIM: {
                    "return_url": "https://lms.example.edu/siteA/../siteB/return"
                }
            },
            subpath_reg,
        )
        == ""
    )


@pytest.mark.django_db
def test_split_issuer_accepts_exact_auth_login_origin_and_rejects_siblings_or_downgrade(
    settings,
) -> None:
    """Canvas-style split issuer accepts exact auth_login_url origin, never siblings or HTTP."""
    from engage.lti.services import (
        LAUNCH_PRESENTATION_CLAIM,
        _extract_safe_return_url,
        _validate_issuer_return_url,
    )

    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
    )

    accepted = "https://school.instructure.com/courses/1/external_tools/2"
    assert (
        _extract_safe_return_url({LAUNCH_PRESENTATION_CLAIM: {"return_url": accepted}}, reg)
        == accepted
    )
    assert _validate_issuer_return_url(accepted, reg, allow_http=False) is None

    # Sibling tenant on the same shared domain must be rejected
    sibling = "https://other.instructure.com/courses/1/external_tools/2"
    assert _extract_safe_return_url({LAUNCH_PRESENTATION_CLAIM: {"return_url": sibling}}, reg) == ""
    assert _validate_issuer_return_url(sibling, reg, allow_http=False) == "origin"

    # Subdomain of auth_login_url must also be rejected (exact origin only)
    subdomain = "https://sub.school.instructure.com/courses/1"
    assert _validate_issuer_return_url(subdomain, reg, allow_http=False) == "origin"

    # HTTP downgrade on split tenant origin must be rejected even when ENGAGE_INSECURE_LOCAL=True
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    downgrade = "http://school.instructure.com/courses/1/external_tools/2"
    assert (
        _extract_safe_return_url({LAUNCH_PRESENTATION_CLAIM: {"return_url": downgrade}}, reg) == ""
    )
    assert _validate_issuer_return_url(downgrade, reg, allow_http=True) == "https"


@pytest.mark.django_db
def test_canvas_course_custom_claim_is_a_single_segment_id(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    """Canvas launch substitution is accepted only as a bounded opaque ID segment."""
    registration.platform_family = "canvas"
    registration.save(update_fields=["platform_family"])
    attempt = _attempt(registration)
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": 731}

    launch = validate_launch_claims(claims, registration, attempt)

    assert launch.lms_course_id == "731"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "course_id",
    ["", "../course", "course/42", "$Canvas.course.id", "?id=42", "x" * 256, True, []],
)
def test_canvas_course_custom_claim_rejects_invalid_ids(
    registration: LTIRegistration, deployment: LTIDeployment, course_id: object
) -> None:
    """Invalid or unexpanded Canvas substitutions never become context identifiers."""
    registration.platform_family = "canvas"
    registration.save(update_fields=["platform_family"])
    attempt = _attempt(registration)
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": course_id}

    with pytest.raises(LTIValidationError, match="Canvas course ID is invalid"):
        validate_launch_claims(claims, registration, attempt)


@pytest.mark.django_db
def test_non_canvas_custom_canvas_course_id_is_ignored(
    registration: LTIRegistration, deployment: LTIDeployment
) -> None:
    """A same-named custom field from Moodle/Open edX does not trigger Canvas validation."""
    attempt = _attempt(registration)
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "$Canvas.course.id"}

    launch = validate_launch_claims(claims, registration, attempt)

    assert launch.lms_course_id == ""


@pytest.mark.django_db
def test_manual_canvas_shared_issuer_without_family_or_provider_captures_course_id() -> None:
    """Manual shared-issuer Canvas registrations capture canvas_course_id."""
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com/",
        client_id="canvas-manual-client",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        source=LTIRegistration.Source.MANUAL,
        platform_family="",
        login_provider=None,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-manual-canvas")
    attempt = _attempt(reg)
    claims = _claims(attempt=attempt, deployment=dep)
    claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "842"}

    launch = validate_launch_claims(claims, reg, attempt)

    assert launch.lms_course_id == "842"

    bad_attempt = _attempt(reg, state="state-2", nonce="nonce-2")
    bad_claims = _claims(attempt=bad_attempt, deployment=dep)
    bad_claims[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "$Canvas.course.id"}
    with pytest.raises(LTIValidationError, match="Canvas course ID is invalid"):
        validate_launch_claims(bad_claims, reg, bad_attempt)


@pytest.mark.django_db
def test_provider_issuer_site_match_is_kind_aware_and_preserves_canvas_exception() -> None:
    """Only Canvas-kind providers get the shared Canvas issuer exception."""
    from engage.lti.provider_sites import provider_matches_issuer_site

    canvas = LoginProvider.objects.create(
        kind="canvas",
        name="Canvas",
        base_url="https://school.instructure.com",
        client_id="canvas-client",
        client_secret_env="CANVAS_SECRET",
    )
    moodle = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url="https://school.instructure.com",
        client_id="moodle-client",
        client_secret_env="MOODLE_SECRET",
    )
    institutional = LoginProvider.objects.create(
        kind="oidc",
        name="Institutional OIDC",
        base_url="https://idp.example.test",
        issuer="https://idp.example.test",
        client_id="oidc-client",
        client_secret_env="OIDC_SECRET",
    )

    assert provider_matches_issuer_site(canvas, "https://school.instructure.com")
    assert provider_matches_issuer_site(canvas, "https://canvas.instructure.com")
    assert not provider_matches_issuer_site(moodle, "https://canvas.instructure.com")
    assert not provider_matches_issuer_site(institutional, "https://idp.example.test")


@pytest.mark.django_db
def test_institutional_provider_origin_is_not_added_to_lti_trust(
    registration: LTIRegistration,
) -> None:
    """OIDC/SAML provider URLs do not widen frame, service, or return URL trust."""
    from engage.lti.advantage import is_allowed_service_url
    from engage.lti.services import _validate_issuer_return_url
    from engage.lti.views import _lms_frame_policy

    provider = LoginProvider.objects.create(
        kind="oidc",
        name="Institutional OIDC",
        base_url="https://idp.example.test",
        issuer="https://idp.example.test",
        client_id="oidc-client",
        client_secret_env="OIDC_SECRET",
    )
    registration.login_provider = provider
    registration.save(update_fields=["login_provider"])
    institutional_url = "https://idp.example.test/callback"

    assert "https://idp.example.test" not in _lms_frame_policy(registration)
    assert not is_allowed_service_url(institutional_url, registration)
    assert (
        _validate_issuer_return_url(institutional_url, registration, allow_http=False) == "origin"
    )


@pytest.mark.django_db
def test_canvas_login_provider_is_added_to_service_frame_and_return_trust(settings) -> None:
    """A kind='canvas' LoginProvider grants service, frame, and return-URL trust for its site."""
    from engage.lti.advantage import is_allowed_service_url
    from engage.lti.services import _validate_issuer_return_url
    from engage.lti.views import _lms_frame_policy

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True
    settings.LTI_FRAME_ANCESTORS = []

    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url="https://school.instructure.com",
        client_id="canvas-oauth-client",
        client_secret_env="CANVAS_SECRET",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-lti-client",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
    )

    assert is_allowed_service_url("https://school.instructure.com/api/lti/courses/1/names", reg)
    assert not is_allowed_service_url("https://other.instructure.com/api/lti/courses/1/names", reg)
    assert not is_allowed_service_url("http://school.instructure.com/api/lti/courses/1/names", reg)

    frame_policy = _lms_frame_policy(reg)
    assert "https://school.instructure.com" in frame_policy
    assert "https://canvas.instructure.com" in frame_policy
    assert "https://sso.canvaslms.com" in frame_policy
    assert "https://other.instructure.com" not in frame_policy

    assert (
        _validate_issuer_return_url(
            "https://school.instructure.com/courses/1/external_tools/2",
            reg,
            allow_http=False,
        )
        is None
    )
    assert (
        _validate_issuer_return_url(
            "https://other.instructure.com/courses/1/external_tools/2",
            reg,
            allow_http=False,
        )
        == "origin"
    )
    assert (
        _validate_issuer_return_url(
            "http://school.instructure.com/courses/1/external_tools/2",
            reg,
            allow_http=True,
        )
        == "https"
    )


@pytest.mark.django_db
def test_vanity_login_provider_and_no_auth_login_wildcard_subdomain(settings) -> None:
    """login_provider.base_url allows exact domain + subpath; auth_login_url has no wildcard."""
    from engage.lti.services import (
        LAUNCH_PRESENTATION_CLAIM,
        _extract_safe_return_url,
        _validate_issuer_return_url,
    )

    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = True

    provider = LoginProvider.objects.create(
        kind="openedx",
        name="University LMS",
        base_url="https://lms.university.edu",
        client_id="oauth-client",
        client_secret_env="TEST_SECRET",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-vanity",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
    )

    vanity_url = "https://lms.university.edu/courses/1"
    assert (
        _extract_safe_return_url({LAUNCH_PRESENTATION_CLAIM: {"return_url": vanity_url}}, reg)
        == vanity_url
    )

    # auth_login_url does NOT allow wildcard subdomain matching
    evil_sub = "https://sub.sso.canvaslms.com/evil"
    assert (
        _extract_safe_return_url({LAUNCH_PRESENTATION_CLAIM: {"return_url": evil_sub}}, reg) == ""
    )
    assert _validate_issuer_return_url(evil_sub, reg, allow_http=False) == "origin"

    # HTTP downgrade on vanity domain is still rejected even with ENGAGE_INSECURE_LOCAL=True
    assert (
        _extract_safe_return_url(
            {LAUNCH_PRESENTATION_CLAIM: {"return_url": "http://lms.university.edu/courses/1"}}, reg
        )
        == ""
    )

    # Subpath enforcement on login_provider.base_url
    subpath_provider = LoginProvider.objects.create(
        kind="moodle",
        name="University Portal A",
        base_url="https://lms.university.edu/portalA",
        client_id="oauth-client-sub",
        client_secret_env="TEST_SECRET_SUB",
    )
    subpath_reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-vanity-subpath",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=subpath_provider,
    )
    assert (
        _validate_issuer_return_url(
            "https://lms.university.edu/portalA/courses/1", subpath_reg, allow_http=False
        )
        is None
    )
    assert (
        _validate_issuer_return_url(
            "https://lms.university.edu/portalB/courses/1", subpath_reg, allow_http=False
        )
        == "origin"
    )


@pytest.mark.django_db
def test_subpath_issuer_with_matching_auth_login_origin_preserves_subpath_isolation() -> None:
    """Subpath issuer does not bypass subpath isolation via same-origin auth_login_url."""
    from engage.lti.services import _validate_issuer_return_url

    reg = LTIRegistration.objects.create(
        issuer="https://lms.edu/siteA",
        client_id="moodle-site-a",
        auth_login_url="https://lms.edu/siteA/mod/lti/auth.php",
        auth_token_url="https://lms.edu/siteA/mod/lti/token.php",
        platform_jwks_url="https://lms.edu/siteA/mod/lti/certs.php",
    )

    assert (
        _validate_issuer_return_url("https://lms.edu/siteA/course/view.php", reg, allow_http=False)
        is None
    )
    assert (
        _validate_issuer_return_url("https://lms.edu/siteB/course/view.php", reg, allow_http=False)
        == "origin"
    )


@pytest.mark.django_db
def test_split_issuer_csp_frame_ancestors_across_lti_views(client, settings) -> None:
    """Split tenant origin is included in frame-ancestors on login, deep-link return, and picker."""
    settings.LTI_FRAME_ANCESTORS = ["https://custom-lms.edu/"]

    LTIRegistration.objects.create(
        issuer="https://unrelated.example.test",
        client_id="unrelated-client-csp",
        auth_login_url="https://unrelated.example.test/oidc/auth",
        auth_token_url="https://unrelated.example.test/oauth/token",
        platform_jwks_url="https://unrelated.example.test/.well-known/jwks.json",
    )
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Vanity Portal",
        base_url="https://lms.university.edu",
        client_id="oauth-client-csp",
        client_secret_env="TEST_SECRET_CSP",
    )
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-csp",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-csp")
    ctx = LTIContext.objects.create(deployment=dep, context_id="ctx-csp", title="Course")
    instructor = User.objects.create_user(email="dl-instructor@university.edu")

    # 1. /lti/login/ includes issuer, split auth_login_url origin, and login_provider origin
    login_res = client.get(
        "/lti/login/",
        {
            "iss": reg.issuer,
            "client_id": reg.client_id,
            "target_link_uri": "http://testserver/lti/launch/",
        },
    )
    assert login_res.status_code == 302
    login_csp = login_res["Content-Security-Policy"]
    assert "https://custom-lms.edu" in login_csp
    assert "https://canvas.instructure.com" in login_csp
    assert "https://school.instructure.com" in login_csp
    assert "https://lms.university.edu" in login_csp
    assert "unrelated.example.test" not in login_csp

    # 2. deep_link_return_view includes split tenant origin and vanity origin in frame-ancestors
    return_session = DeepLinkSession.objects.create(
        user=instructor,
        registration=reg,
        deployment=dep,
        context=ctx,
        return_url="https://school.instructure.com/courses/1/deep_linking_response",
        signed_jwt="signed-jwt",
        consumed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)
    return_res = client.get(f"/lti/deep-link/{return_session.id}/return/")
    assert return_res.status_code == 200
    expected_ancestors = (
        "frame-ancestors https://custom-lms.edu https://canvas.instructure.com "
        "https://school.instructure.com https://lms.university.edu;"
    )
    return_csp = return_res["Content-Security-Policy"]
    assert expected_ancestors in return_csp
    assert "unrelated.example.test" not in return_csp
    assert return_res["Referrer-Policy"] == "no-referrer"
    assert "no-store" in return_res["Cache-Control"]
    assert "base-uri 'none'" in return_csp

    # 3. deep_link_picker_view includes split tenant origin and vanity origin in frame-ancestors
    raw_picker_token = "framed-split-issuer-token"
    DeepLinkSession.objects.create(
        user=instructor,
        registration=reg,
        deployment=dep,
        context=ctx,
        return_url="https://school.instructure.com/courses/1/deep_linking_response",
        framed=True,
        token_hash=_digest(raw_picker_token),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    picker_res = client.get(f"/lti/deep-link/{raw_picker_token}/picker")
    assert picker_res.status_code == 200
    picker_csp = picker_res["Content-Security-Policy"]
    assert expected_ancestors in picker_csp
    assert "unrelated.example.test" not in picker_csp
    assert "form-action 'self' https://school.instructure.com" in picker_csp


@pytest.mark.django_db
def test_deep_link_return_view_rejects_non_http_return_url(client):
    instructor = User.objects.create_user(email="dl_bad_url@example.com")
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.test",
        client_id="dl-bad-url-client",
        auth_login_url="https://lms.example.test/oidc/auth",
        auth_token_url="https://lms.example.test/oauth/token",
        platform_jwks_url="https://lms.example.test/.well-known/jwks.json",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-bad-url")
    ctx = LTIContext.objects.create(deployment=dep, context_id="ctx-bad-url", title="Course")
    session = DeepLinkSession.objects.create(
        user=instructor,
        registration=reg,
        deployment=dep,
        context=ctx,
        return_url="javascript://lms.example.test/%0aalert(1)",
        signed_jwt="signed-jwt",
        consumed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    client.force_login(instructor)
    res = client.get(f"/lti/deep-link/{session.id}/return/")
    assert res.status_code == 400


@pytest.mark.django_db
def test_launch_view_landing_and_post_attempt_failure_csp(
    client, monkeypatch, settings, registration, deployment
):
    from engage.lti.services import LAUNCH_PRESENTATION_CLAIM

    settings.LTI_FRAME_ANCESTORS = []
    LTIRegistration.objects.create(
        issuer="https://unrelated.example.test",
        client_id="unrelated-client",
        auth_login_url="https://unrelated.example.test/oidc/auth",
        auth_token_url="https://unrelated.example.test/oauth/token",
        platform_jwks_url="https://unrelated.example.test/.well-known/jwks.json",
    )
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    claims = _claims(attempt=attempt, deployment=deployment)
    claims[LAUNCH_PRESENTATION_CLAIM] = {"document_target": "iframe"}
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: claims,
    )

    ok_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert ok_res.status_code == 200
    assert ok_res["Referrer-Policy"] == "no-referrer"
    assert "no-store" in ok_res["Cache-Control"]
    assert ok_res["Content-Security-Policy"] == f"frame-ancestors {registration.issuer}"

    # Failure after resolving attempt still returns frame-ancestors 'none'
    client.cookies[CORRELATION_COOKIE] = "wrong-binding"
    fail_res = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert fail_res.status_code == 400
    assert fail_res["Content-Security-Policy"] == "frame-ancestors 'none'"


@pytest.mark.django_db
def test_canvas_user_id_extraction_and_validation(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    """Canvas canvas_user_id custom claim is validated and ignores literal placeholder."""
    registration.platform_family = "canvas"
    registration.save(update_fields=["platform_family"])

    # 1. Valid numeric or string canvas_user_id persists onto PendingLaunch.
    attempt1 = _attempt(registration)
    claims1 = _claims(attempt=attempt1, deployment=deployment)
    claims1[LTI_CUSTOM_CLAIM] = {"canvas_course_id": "42", "canvas_user_id": 2001}
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr("engage.lti.views.validate_signed_launch", lambda req, reg: claims1)

    res1 = client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"})
    assert res1.status_code == 303
    assert PendingLaunch.objects.get().lms_user_id == "2001"

    # 2. Literal unsubstituted $Canvas.user.id is ignored cleanly (empty lms_user_id).
    attempt2 = _attempt(registration, state="state-2", nonce="nonce-2")
    claims2 = _claims(attempt=attempt2, deployment=deployment)
    claims2[LTI_CUSTOM_CLAIM] = {"canvas_user_id": "$Canvas.user.id"}
    launch2 = validate_launch_claims(claims2, registration, attempt2)
    assert launch2.lms_user_id == ""

    # 3. Malformed bool / whitespace / overlong canvas_user_id raises LTIValidationError.
    for bad_uid in (True, "", "bad user", "u\n1", "x" * 256, ["1"]):
        bad_attempt = _attempt(registration, state=f"bad-{bad_uid!r}", nonce="nonce-2")
        bad_claims = _claims(attempt=bad_attempt, deployment=deployment)
        bad_claims[LTI_CUSTOM_CLAIM] = {"canvas_user_id": bad_uid}
        with pytest.raises(LTIValidationError, match="Canvas user ID is invalid"):
            validate_launch_claims(bad_claims, registration, bad_attempt)


@pytest.mark.django_db
def test_openedx_username_extraction_prefers_ext_and_falls_back_to_preferred_username(
    registration: LTIRegistration,
    deployment: LTIDeployment,
) -> None:
    """Open edX registrations extract ext.user_username or preferred_username into lms_user_id."""
    from engage.lti.services import LTI_EXT_CLAIM

    registration.platform_family = "openedx"
    registration.save(update_fields=["platform_family"])

    a1 = _attempt(registration, state="edx-s1", nonce="nonce-2")
    c1 = _claims(attempt=a1, deployment=deployment)
    c1[LTI_EXT_CLAIM] = {"user_username": "staff_alice"}
    c1["preferred_username"] = "ignored_fallback"
    assert validate_launch_claims(c1, registration, a1).lms_user_id == "staff_alice"

    a2 = _attempt(registration, state="edx-s2", nonce="nonce-2")
    c2 = _claims(attempt=a2, deployment=deployment)
    c2["preferred_username"] = "student_bob"
    assert validate_launch_claims(c2, registration, a2).lms_user_id == "student_bob"

    a3 = _attempt(registration, state="edx-s3", nonce="nonce-2")
    c3 = _claims(attempt=a3, deployment=deployment)
    assert validate_launch_claims(c3, registration, a3).lms_user_id == ""
