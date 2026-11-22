from __future__ import annotations

import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import (
    LaunchGrant,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
from engage.lti.services import (
    CORRELATION_COOKIE,
    LTI_CONTEXT_CLAIM,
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
def test_lti_login_frames_only_static_and_enabled_registration_origins(
    client, settings, registration
):
    settings.LTI_FRAME_ANCESTORS = ["https://custom-lms.edu/"]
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

    registration.enabled = False
    registration.save(update_fields=["enabled"])
    response = client.get("/lti/login/", args)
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
