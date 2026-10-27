from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import QuerySet
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from engage.accounts.models import User
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import ROLE_PREFIX
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    appoint_officer,
    approve_membership,
    archive_organization,
    associate_organization,
    create_membership_for_staff,
    leave_membership,
    remove_member,
    request_membership,
    restore_membership,
)


@pytest.fixture
def staff(db):
    return User.objects.create_user(
        email="staff@example.edu",
        display_name="Campus staff",
        is_staff=True,
    )


@pytest.fixture
def organization(staff):
    return Organization.objects.create(
        slug="robotics",
        name="Robotics Club",
        created_by=staff,
        membership_policy=Organization.MembershipPolicy.APPROVAL,
    )


@pytest.mark.django_db
def test_membership_approval_officer_removal_and_restore(organization, staff):
    user = User.objects.create_user(email="learner@example.edu")
    membership = request_membership(organization, user)

    assert membership.state == Membership.State.PENDING
    membership = approve_membership(staff, membership)
    assert membership.state == Membership.State.ACTIVE

    officer = appoint_officer(staff, membership, title="President")
    assert officer.role == Membership.Role.OFFICER
    with pytest.raises(PermissionDenied):
        remove_member(user, officer)

    with pytest.raises(ValidationError):
        leave_membership(user, officer)

    from engage.organizations.services import create_membership_for_staff

    create_membership_for_staff(staff, organization, staff, role=Membership.Role.OFFICER)
    membership = leave_membership(user, officer)
    assert membership.state == Membership.State.LEFT
    membership = request_membership(organization, user)
    assert membership.state == Membership.State.PENDING
    assert membership.role == Membership.Role.MEMBER

    membership = approve_membership(staff, membership)
    membership = remove_member(staff, membership)
    assert membership.state == Membership.State.REMOVED
    with pytest.raises(PermissionDenied):
        request_membership(organization, user)
    membership = restore_membership(staff, membership)
    assert membership.state == Membership.State.ACTIVE
    assert membership.role == Membership.Role.MEMBER


@pytest.mark.django_db
def test_archived_organization_rejects_participation(organization, staff):
    archive_organization(staff, organization)
    user = User.objects.create_user(email="learner@example.edu")

    with pytest.raises(ValidationError):
        request_membership(organization, user)


class _InlineExecutor:
    """Runs email deliveries synchronously so a test can assert on mail.outbox."""

    def submit(self, fn: Callable[..., object], *args: object, **kwargs: object) -> None:
        fn(*args, **kwargs)


@pytest.fixture
def inline_email(monkeypatch):
    monkeypatch.setattr("engage.notifications._email_executor", _InlineExecutor())


@pytest.mark.django_db
def test_membership_request_emails_the_learner(
    organization, django_capture_on_commit_callbacks, inline_email
):
    user = User.objects.create_user(email="learner@example.edu")

    with django_capture_on_commit_callbacks(execute=True):
        membership = request_membership(organization, user)

    assert membership.state == Membership.State.PENDING
    [message] = mail.outbox
    assert message.to == ["learner@example.edu"]
    assert message.subject == "Robotics Club membership update"
    assert message.body == "Your membership in Robotics Club is now pending."


@pytest.mark.django_db
def test_email_failure_does_not_rollback_membership(
    organization, monkeypatch, django_capture_on_commit_callbacks, inline_email
):
    attempts: list[dict[str, object]] = []

    def fail(**kwargs: object) -> None:
        attempts.append(kwargs)
        raise OSError("SMTP unavailable")

    monkeypatch.setattr("engage.notifications.get_connection", fail)
    user = User.objects.create_user(email="learner@example.edu")

    with django_capture_on_commit_callbacks(execute=True):
        membership = request_membership(organization, user)

    assert len(attempts) == 1
    assert mail.outbox == []
    assert Membership.objects.get(pk=membership.pk).state == Membership.State.PENDING


@pytest.mark.django_db
def test_membership_and_user_history_are_protected(organization, staff):
    user = User.objects.create_user(email="learner@example.edu")
    request_membership(organization, user)

    with pytest.raises(ProtectedError):
        organization.delete()
    with pytest.raises(ProtectedError):
        user.delete()


@pytest.mark.django_db
def test_context_association_requires_instructor_grant(organization, staff):
    user = User.objects.create_user(email="instructor@example.edu")
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="deployment-1",
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="course-1",
        title="Campus course",
    )
    with pytest.raises(PermissionDenied):
        associate_organization(staff, context, organization)

    grant = LaunchGrant.objects.create(
        user=user,
        session_key="session-1",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="resource-1",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=timezone.now() + timedelta(minutes=5),
        elevated_role_expires_at=timezone.now() + timedelta(minutes=5),
    )

    association = associate_organization(
        user,
        context,
        organization,
        launch_grant=grant,
        current_session_key="session-1",
    )

    assert association.organization_id == organization.pk
    assert (
        associate_organization(
            user,
            context,
            organization,
            launch_grant=grant,
            current_session_key="session-1",
        ).pk
        == association.pk
    )

    grant.recognized_roles = [f"{ROLE_PREFIX}Learner"]
    grant.save(update_fields=("recognized_roles",))
    with pytest.raises(PermissionDenied):
        associate_organization(
            user,
            context,
            organization,
            launch_grant=grant,
            current_session_key="session-1",
        )

    grant.recognized_roles = [f"{ROLE_PREFIX}Instructor"]
    grant.save(update_fields=("recognized_roles",))
    with pytest.raises(PermissionDenied):
        associate_organization(user, context, organization, launch_grant=grant)
    with pytest.raises(PermissionDenied):
        associate_organization(
            user,
            context,
            organization,
            launch_grant=grant,
            current_session_key="another-session",
        )


@pytest.mark.django_db
def test_officers_permitted_to_edit_club_profile_excluding_staff_fields(organization, staff):
    from engage.organizations.services import appoint_officer, update_organization

    user = User.objects.create_user(email="officer@example.edu")
    membership = request_membership(organization, user)
    membership = approve_membership(staff, membership)
    appoint_officer(staff, membership, title="President")

    # 1. Officer can edit allowed non-staff fields
    updated = update_organization(
        user,
        organization,
        description="Updated robotics club description",
        tagline="Innovating together",
        website_url="https://robotics.example.edu",
    )
    assert updated.description == "Updated robotics club description"
    assert updated.tagline == "Innovating together"

    # 2. Officer cannot edit staff-only fields
    for field in ("name", "slug", "category", "visibility", "status"):
        with pytest.raises(PermissionDenied, match="Only campus staff can edit"):
            update_organization(user, organization, **{field: "unauthorized_change"})

    # 3. Regular member cannot edit
    regular_user = User.objects.create_user(email="regular@example.edu")
    m2 = request_membership(organization, regular_user)
    approve_membership(staff, m2)
    with pytest.raises(PermissionDenied, match="You cannot edit this organization"):
        update_organization(regular_user, organization, description="Hacked")


@pytest.mark.django_db
def test_membership_writers_lock_the_organization_before_the_membership(
    organization, staff, monkeypatch
):
    leaver = User.objects.create_user(email="leaver@example.edu")
    other = User.objects.create_user(email="other@example.edu")
    create_membership_for_staff(staff, organization, leaver, role=Membership.Role.OFFICER)
    create_membership_for_staff(staff, organization, other, role=Membership.Role.OFFICER)
    membership = Membership.objects.get(organization=organization, user=leaver)
    locked: list[str] = []
    original = QuerySet.select_for_update

    def record(self: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        locked.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    leave_membership(leaver, membership)
    assert locked[:2] == ["Organization", "Membership"]


@pytest.mark.django_db(transaction=True)
def test_concurrent_join_and_officer_leave_do_not_deadlock(staff, race):
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    for index in range(5):
        organization = Organization.objects.create(
            slug=f"race-club-{index}", name=f"Race club {index}", created_by=staff
        )
        leaver = User.objects.create_user(email=f"leaver-{index}@example.edu")
        other = User.objects.create_user(email=f"other-{index}@example.edu")
        create_membership_for_staff(staff, organization, leaver, role=Membership.Role.OFFICER)
        create_membership_for_staff(staff, organization, other, role=Membership.Role.OFFICER)
        membership = Membership.objects.get(organization=organization, user=leaver)

        outcomes = race(
            partial(request_membership, organization, leaver),
            partial(leave_membership, leaver, membership),
        )
        assert all(
            o is None or isinstance(o, (ValidationError, PermissionDenied)) for o in outcomes
        ), outcomes
