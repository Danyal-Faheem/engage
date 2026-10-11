from __future__ import annotations

import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone

from engage.lti.models import (
    LaunchGrant,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    OIDCLoginAttempt,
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


def _attempt(registration, *, state="state-1", nonce="nonce-1", binding="binding-1"):
    return OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(binding),
        expected_target="http://testserver/lti/launch/",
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
def test_login_uses_exact_registration_and_hashes_transaction_secrets(client, registration):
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

    assert response.status_code == 200
    assert "__ENGAGE_BOOTSTRAP__" in response.content.decode()
    attempt.refresh_from_db()
    assert attempt.consumed_at is not None
    assert LTIIdentity.objects.count() == 1
    grant = LaunchGrant.objects.get()
    assert grant.user.lti_identities.get().subject == "subject-1"
    assert grant.recognized_roles == [f"{ROLE_PREFIX}Learner"]
    assert grant.context.context_id == "context-1"


@pytest.mark.django_db
def test_replay_is_rejected_after_atomic_consumption(client, monkeypatch, registration, deployment):
    attempt = _attempt(registration)
    client.cookies[CORRELATION_COOKIE] = "binding-1"
    monkeypatch.setattr(
        "engage.lti.views.validate_signed_launch",
        lambda request, configured: _claims(attempt=attempt, deployment=deployment),
    )
    payload = {"state": "state-1", "id_token": "opaque"}

    assert client.post("/lti/launch/", payload).status_code == 200
    assert client.post("/lti/launch/", payload).status_code == 400
    assert LaunchGrant.objects.count() == 1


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

    assert (
        client.post("/lti/launch/", {"state": "state-1", "id_token": "opaque"}).status_code == 200
    )
    first_grant = LaunchGrant.objects.get()
    client.cookies[CORRELATION_COOKIE] = "binding-2"
    assert (
        client.post("/lti/launch/", {"state": "state-2", "id_token": "opaque"}).status_code == 200
    )
    first_grant.refresh_from_db()
    assert first_grant.revoked_at is not None
    assert LaunchGrant.objects.filter(revoked_at__isnull=True).count() == 1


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
