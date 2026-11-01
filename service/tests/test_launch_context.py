from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import (
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import (
    INSTITUTION_ROLE_PREFIX,
    ROLE_PREFIX,
    SESSION_GRANT_KEY,
    _digest,
    grant_for_context,
    issue_launch_grant,
    load_launch_grant,
)
from engage.organizations.models import ContextOrganization, Organization


@pytest.fixture
def launch_context(db):
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.test",
        client_id="engage-client",
        auth_login_url="https://lms.example.test/oidc/auth",
        auth_token_url="https://lms.example.test/oauth/token",
        platform_jwks_url="https://lms.example.test/.well-known/jwks.json",
    )
    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="deployment-1",
    )
    return LTIContext.objects.create(
        deployment=deployment,
        context_id="context-1",
        title="Campus course",
    )


def _grant_for(client, user, context, *, roles=None, elevated=True):
    client.force_login(user)
    grant = LaunchGrant.objects.create(
        user=user,
        session_key="pending",
        registration=context.deployment.registration,
        deployment=context.deployment,
        context=context,
        resource_link_id="resource-1",
        recognized_roles=roles or [f"{ROLE_PREFIX}Instructor"],
        expires_at=timezone.now() + timedelta(hours=1),
        elevated_role_expires_at=(timezone.now() + timedelta(minutes=10) if elevated else None),
    )
    session = client.session
    session[SESSION_GRANT_KEY] = str(grant.pk)
    session.save()
    grant.session_key = _digest(session.session_key)
    grant.save(update_fields=("session_key",))
    return grant


@pytest.mark.django_db
def test_launch_grant_loader_requires_exact_browser_binding(client, launch_context):
    user = User.objects.create_user(email="instructor@example.edu")
    grant = _grant_for(client, user, launch_context)

    assert load_launch_grant(client.get("/").wsgi_request).pk == grant.pk

    grant.recognized_roles = [f"{INSTITUTION_ROLE_PREFIX}Administrator"]
    grant.save(update_fields=("recognized_roles",))
    assert load_launch_grant(client.get("/").wsgi_request).pk == grant.pk

    grant.session_key = "another-session"
    grant.save(update_fields=("session_key",))
    with pytest.raises(PermissionDenied):
        load_launch_grant(client.get("/").wsgi_request)


@pytest.mark.django_db
def test_launch_grant_loader_rejects_null_context_and_missing_elevation(client, launch_context):
    user = User.objects.create_user(email="learner@example.edu")
    grant = _grant_for(
        client,
        user,
        launch_context,
        roles=[f"{ROLE_PREFIX}Learner"],
        elevated=False,
    )

    with pytest.raises(PermissionDenied):
        load_launch_grant(client.get("/").wsgi_request)

    grant.context = None
    grant.save(update_fields=("context",))
    with pytest.raises(PermissionDenied):
        load_launch_grant(client.get("/").wsgi_request, require_elevated=False)


@pytest.mark.django_db
def test_association_requires_csrf_and_elevated_launch(client, launch_context):
    organization = Organization.objects.create(
        slug="robotics",
        name="Robotics Club",
        visibility=Organization.Visibility.LISTED,
    )
    user = User.objects.create_user(email="instructor@example.edu")
    grant = _grant_for(client, user, launch_context)
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies.update(client.cookies)
    csrf_client.force_login(user)
    session = csrf_client.session
    session[SESSION_GRANT_KEY] = str(grant.pk)
    session.save()
    grant.session_key = _digest(session.session_key)
    grant.save(update_fields=("session_key",))

    associate_url = f"/api/v1/organizations/{organization.slug}/associate-context/"
    payload = {"context": str(launch_context.pk)}

    assert (
        csrf_client.post(
            associate_url,
            data=payload,
            content_type="application/json",
        ).status_code
        == 403
    )
    org_list = csrf_client.get("/api/v1/organizations/")
    assert org_list.status_code == 200
    token = csrf_client.cookies["csrftoken"].value
    response = csrf_client.post(
        associate_url,
        data=payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=token,
    )
    assert response.status_code in {200, 201}
    assert ContextOrganization.objects.filter(
        context=launch_context, organization=organization
    ).exists()

    grant.elevated_role_expires_at = timezone.now() - timedelta(seconds=1)
    grant.save(update_fields=("elevated_role_expires_at",))
    assert (
        csrf_client.post(
            associate_url,
            data=payload,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_multi_context_grants_in_single_session(client, launch_context):
    """Verify that multiple course contexts launched in one session coexist."""
    user = User.objects.create_user(email="instructor@example.edu")

    pending_1 = PendingLaunch.objects.create(
        token_hash=_digest("token-1"),
        correlation_hash=_digest("corr-1"),
        registration=launch_context.deployment.registration,
        deployment=launch_context.deployment,
        subject="subject-1",
        context=launch_context,
        resource_link_id="resource-1",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    context_2 = LTIContext.objects.create(
        deployment=launch_context.deployment,
        context_id="context-2",
        title="Second Course",
    )
    pending_2 = PendingLaunch.objects.create(
        token_hash=_digest("token-2"),
        correlation_hash=_digest("corr-2"),
        registration=context_2.deployment.registration,
        deployment=context_2.deployment,
        subject="subject-1",
        context=context_2,
        resource_link_id="resource-2",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    req1 = client.get("/").wsgi_request
    grant_1 = issue_launch_grant(req1, pending_1, user)
    req1.session.save()
    client.cookies[settings.SESSION_COOKIE_NAME] = req1.session.session_key

    req2 = client.get("/").wsgi_request
    grant_2 = issue_launch_grant(req2, pending_2, user)
    req2.session.save()
    client.cookies[settings.SESSION_COOKIE_NAME] = req2.session.session_key

    req3 = client.get("/").wsgi_request
    g1 = grant_for_context(req3, launch_context.pk)
    g2 = grant_for_context(req3, context_2.pk)
    assert g1 is not None and g1.pk == grant_1.pk
    assert g2 is not None and g2.pk == grant_2.pk

    # Verify /api/v1/auth/me/ returns both contexts
    res = client.get("/api/v1/auth/me/")
    assert res.status_code == 200
    contexts = res.json()["contexts"]
    assert len(contexts) == 2
    context_ids = {c["id"] for c in contexts}
    assert str(launch_context.pk) in context_ids
    assert str(context_2.pk) in context_ids


@pytest.mark.django_db
def test_grant_for_context_unauthenticated_returns_none(client, launch_context):
    """Verify that unauthenticated request to grant_for_context returns None."""
    user = User.objects.create_user(email="instructor@example.edu")
    _grant_for(client, user, launch_context)

    anon_client = Client()
    req = anon_client.get("/").wsgi_request
    assert not getattr(req.user, "is_authenticated", False)
    assert grant_for_context(req, launch_context.pk) is None
