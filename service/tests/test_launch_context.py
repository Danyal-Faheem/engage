from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import (
    INSTITUTION_ROLE_PREFIX,
    ROLE_PREFIX,
    SESSION_GRANT_KEY,
    _digest,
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

    assert csrf_client.post("/organizations/robotics/associate/").status_code == 403
    detail = csrf_client.get("/organizations/robotics/")
    token = csrf_client.cookies["csrftoken"].value
    response = csrf_client.post(
        "/organizations/robotics/associate/",
        HTTP_X_CSRFTOKEN=token,
    )
    assert detail.status_code == 200
    assert response.status_code == 302
    assert ContextOrganization.objects.filter(
        context=launch_context, organization=organization
    ).exists()

    grant.elevated_role_expires_at = timezone.now() - timedelta(seconds=1)
    grant.save(update_fields=("elevated_role_expires_at",))
    assert (
        csrf_client.post(
            "/organizations/robotics/associate/",
            HTTP_X_CSRFTOKEN=token,
        ).status_code
        == 403
    )
