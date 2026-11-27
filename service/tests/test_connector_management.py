"""Tests for operator commands: engage_connector_purge and engage_forget_lms_user."""

from __future__ import annotations

import io
import uuid
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SyncJob,
)
from engage.events.models import Event
from engage.identity.models import LoginProvider
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
)
from engage.organizations.models import Membership, Organization


@pytest.fixture
def test_user(db: Any) -> User:
    """Fixture providing a test user."""
    return User.objects.create_user(email="operator-test@example.edu")


@pytest.fixture
def test_login_provider(db: Any) -> LoginProvider:
    """Fixture providing a test LoginProvider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Test Provider",
        base_url="https://lms.example.edu",
        client_id="test-client-id",
        client_secret_env="TEST_CLIENT_SECRET",
    )


@pytest.fixture
def connector(test_login_provider: LoginProvider) -> Connector:
    """Fixture providing a test Connector."""
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test Campus LMS",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        client_id="test-connector-client",
        client_secret_env="TEST_CONNECTOR_SECRET",
    )


@pytest.fixture
def connector_hierarchy(connector: Connector, test_user: User) -> dict[str, Any]:
    """Fixture creating a full course, group, enrollment, and sync job hierarchy."""
    course_space = Organization.objects.create(
        name="Course Space 101",
        slug="course-101",
        created_by=test_user,
        kind=Organization.Kind.COURSE_SPACE,
    )
    group_space = Organization.objects.create(
        name="Cohort Alpha Space",
        slug="cohort-alpha",
        created_by=test_user,
        kind=Organization.Kind.COURSE_SPACE,
    )

    course = Course.objects.create(
        connector=connector,
        external_id="course-v1:Engage+CS101+2026",
        title="Intro to CS",
        space=course_space,
    )
    course_group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="cohort-alpha",
        name="Cohort Alpha",
        space=group_space,
    )
    external_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="lms-learner-1",
        username="learner1",
        user=test_user,
    )
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=external_user,
        role=Enrollment.Role.LEARNER,
    )
    group_membership = CourseGroupMembership.objects.create(
        group=course_group,
        enrollment=enrollment,
    )
    sync_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
    )

    # Sync membership in course space for test_user
    sync_membership = Membership.objects.create(
        organization=course_space,
        user=test_user,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.SYNC,
    )
    # Manual membership in course space for another user
    manual_user = User.objects.create_user(email="manual-student@example.edu")
    manual_membership = Membership.objects.create(
        organization=course_space,
        user=manual_user,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.MANUAL,
    )

    return {
        "course_space": course_space,
        "group_space": group_space,
        "course": course,
        "course_group": course_group,
        "external_user": external_user,
        "enrollment": enrollment,
        "group_membership": group_membership,
        "sync_job": sync_job,
        "sync_membership": sync_membership,
        "manual_membership": manual_membership,
    }


# --- engage_connector_purge tests ---


@pytest.mark.django_db
def test_purge_invalid_connector_uuid() -> None:
    """Test purge command aborts on malformed connector UUID."""
    with pytest.raises(CommandError, match="Invalid connector UUID"):
        call_command("engage_connector_purge", "not-a-uuid")


@pytest.mark.django_db
def test_purge_nonexistent_connector() -> None:
    """Test purge command aborts if connector does not exist."""
    random_id = str(uuid.uuid4())
    with pytest.raises(CommandError, match="not found"):
        call_command("engage_connector_purge", random_id)


@pytest.mark.django_db
def test_purge_dry_run_preserves_records(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test --dry-run accurately counts and does not delete or alter any data."""
    out = io.StringIO()
    call_command("engage_connector_purge", str(connector.id), dry_run=True, stdout=out)
    output = out.getvalue()

    assert "[DRY-RUN] Spaces: 2 would be archived." in output
    assert "[DRY-RUN] Courses: 1 would be purged." in output
    assert "[DRY-RUN] CourseGroups: 1 would be purged." in output
    assert "[DRY-RUN] Enrollments: 1 would be purged." in output
    assert "[DRY-RUN] CourseGroupMemberships: 1 would be purged." in output
    assert "[DRY-RUN] ExternalUsers: 1 would be purged." in output
    assert "[DRY-RUN] SyncJobs: 1 would be purged." in output

    # Verify no records deleted or updated
    assert Course.objects.filter(id=connector_hierarchy["course"].id).exists()
    assert CourseGroup.objects.filter(id=connector_hierarchy["course_group"].id).exists()
    assert Enrollment.objects.filter(id=connector_hierarchy["enrollment"].id).exists()
    assert ExternalUser.objects.filter(id=connector_hierarchy["external_user"].id).exists()
    assert SyncJob.objects.filter(id=connector_hierarchy["sync_job"].id).exists()
    course_space = Organization.objects.get(id=connector_hierarchy["course_space"].id)
    assert course_space.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_purge_fails_when_sync_job_running(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test purge command aborts with CommandError if connector has active running sync jobs."""
    SyncJob.objects.create(
        connector=connector,
        course=connector_hierarchy["course"],
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
    )
    with pytest.raises(CommandError, match="has active running sync jobs"):
        call_command("engage_connector_purge", str(connector.id))


@pytest.mark.django_db
def test_purge_execution_archives_spaces_and_purges_mirror_rows(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test live execution archives spaces and removes mirror rows while preserving spaces."""
    assert connector.enabled is True
    out = io.StringIO()
    call_command("engage_connector_purge", str(connector.id), stdout=out)
    output = out.getvalue()

    assert "purged successfully" in output
    assert "- 2 space(s) archived." in output
    assert "- 1 course(s) purged." in output
    assert "- 1 course group(s) purged." in output
    assert "- 1 enrollment(s) purged." in output
    assert "- 1 group membership(s) purged." in output
    assert "- 1 external user(s) purged." in output
    assert "- 1 sync job(s) purged." in output

    # Check spaces remain and are archived
    course_space = Organization.objects.get(id=connector_hierarchy["course_space"].id)
    group_space = Organization.objects.get(id=connector_hierarchy["group_space"].id)
    assert course_space.status == Organization.Status.ARCHIVED
    assert group_space.status == Organization.Status.ARCHIVED

    # Check mirror rows deleted
    assert not Course.objects.filter(id=connector_hierarchy["course"].id).exists()
    assert not CourseGroup.objects.filter(id=connector_hierarchy["course_group"].id).exists()
    assert not CourseGroupMembership.objects.filter(
        id=connector_hierarchy["group_membership"].id
    ).exists()
    assert not Enrollment.objects.filter(id=connector_hierarchy["enrollment"].id).exists()
    assert not ExternalUser.objects.filter(id=connector_hierarchy["external_user"].id).exists()
    assert not SyncJob.objects.filter(id=connector_hierarchy["sync_job"].id).exists()

    # Check connector itself and user remain, and connector was disabled
    connector.refresh_from_db()
    assert connector.enabled is False
    assert Connector.objects.filter(id=connector.id).exists()
    assert User.objects.filter(id=connector_hierarchy["external_user"].user.id).exists()


# --- engage_forget_lms_user tests ---


@pytest.mark.django_db
def test_forget_invalid_connector_uuid() -> None:
    """Test forget command aborts on invalid connector UUID."""
    with pytest.raises(CommandError, match="Invalid connector UUID"):
        call_command("engage_forget_lms_user", "invalid-uuid", "ext-1")


@pytest.mark.django_db
def test_forget_nonexistent_connector() -> None:
    """Test forget command aborts if connector does not exist."""
    random_id = str(uuid.uuid4())
    with pytest.raises(CommandError, match="not found"):
        call_command("engage_forget_lms_user", random_id, "ext-1")


@pytest.mark.django_db
def test_forget_nonexistent_external_user(connector: Connector) -> None:
    """Test forget command aborts if external user does not exist."""
    with pytest.raises(CommandError, match="ExternalUser 'unknown-user' not found"):
        call_command("engage_forget_lms_user", str(connector.id), "unknown-user")


@pytest.mark.django_db
def test_forget_dry_run_preserves_records(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test --dry-run reports affected records without deleting or altering state."""
    ext_user = connector_hierarchy["external_user"]

    out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        ext_user.external_user_id,
        dry_run=True,
        stdout=out,
    )
    output = out.getvalue()

    assert f"[DRY-RUN] Forget ExternalUser '{ext_user.external_user_id}'" in output
    assert "[DRY-RUN] ExternalUser: 1 record would be deleted." in output
    assert "[DRY-RUN] Enrollments: 1 would be deleted." in output
    assert "[DRY-RUN] CourseGroupMemberships: 1 would be deleted." in output
    assert "[DRY-RUN] Sync memberships: 1 would be removed." in output

    # Verify no state changes
    assert ExternalUser.objects.filter(id=ext_user.id).exists()
    assert Enrollment.objects.filter(id=connector_hierarchy["enrollment"].id).exists()
    assert CourseGroupMembership.objects.filter(
        id=connector_hierarchy["group_membership"].id
    ).exists()
    sync_mem = Membership.objects.get(id=connector_hierarchy["sync_membership"].id)
    assert sync_mem.state == Membership.State.ACTIVE


@pytest.mark.django_db
def test_forget_execution_linked_user(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test forget command removes mirror records and transitions sync memberships to REMOVED."""
    ext_user = connector_hierarchy["external_user"]

    # Also create an unrelated organization membership for the user
    unrelated_org = Organization.objects.create(
        name="Robotics Club", slug="robotics-club", created_by=ext_user.user
    )
    unrelated_mem = Membership.objects.create(
        organization=unrelated_org,
        user=ext_user.user,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.SYNC,
    )

    out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        ext_user.external_user_id,
        stdout=out,
    )
    output = out.getvalue()

    assert f"ExternalUser '{ext_user.external_user_id}' forgotten successfully:" in output
    assert "- 1 external user record deleted." in output
    assert "- 1 enrollment(s) deleted." in output
    assert "- 1 course group membership(s) deleted." in output
    assert "- 1 sync membership(s) removed." in output

    # Check mirror records deleted
    assert not ExternalUser.objects.filter(id=ext_user.id).exists()
    assert not Enrollment.objects.filter(id=connector_hierarchy["enrollment"].id).exists()
    assert not CourseGroupMembership.objects.filter(
        id=connector_hierarchy["group_membership"].id
    ).exists()

    # Check sync membership transitioned to REMOVED with audit fields
    sync_mem = Membership.objects.get(id=connector_hierarchy["sync_membership"].id)
    assert sync_mem.state == Membership.State.REMOVED
    assert sync_mem.role == Membership.Role.MEMBER
    assert sync_mem.removed_at is not None
    assert sync_mem.updated_at is not None

    # Check manual membership in same course space was NOT touched
    manual_mem = Membership.objects.get(id=connector_hierarchy["manual_membership"].id)
    assert manual_mem.state == Membership.State.ACTIVE

    # Check unrelated org membership was NOT touched
    assert Membership.objects.get(id=unrelated_mem.id).state == Membership.State.ACTIVE

    # Check user account preserved
    assert User.objects.filter(id=ext_user.user.id).exists()


@pytest.mark.django_db
def test_forget_execution_unlinked_user(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test forget command handles unlinked ExternalUser without errors."""
    unlinked_ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="lms-unlinked-learner",
        username="unlinked",
        user=None,
    )
    enrollment = Enrollment.objects.create(
        course=connector_hierarchy["course"],
        external_user=unlinked_ext_user,
        role=Enrollment.Role.LEARNER,
    )

    out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        unlinked_ext_user.external_user_id,
        stdout=out,
    )
    output = out.getvalue()

    assert "- 1 external user record deleted." in output
    assert "- 1 enrollment(s) deleted." in output
    assert "- 0 course group membership(s) deleted." in output
    assert "- 0 sync membership(s) removed." in output
    assert not ExternalUser.objects.filter(id=unlinked_ext_user.id).exists()
    assert not Enrollment.objects.filter(id=enrollment.id).exists()


@pytest.mark.django_db
def test_forget_revokes_program_space_sync_membership(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """Test forget command revokes sync memberships in Program spaces."""
    ext_user = connector_hierarchy["external_user"]
    program_space = Organization.objects.create(
        name="CS Honours Program",
        slug="cs-honours-prog",
        created_by=ext_user.user,
        kind=Organization.Kind.COURSE_SPACE,
    )
    program = Program.objects.create(
        name="CS Honours",
        space=program_space,
    )
    program.courses.add(connector_hierarchy["course"])

    prog_membership = Membership.objects.create(
        organization=program_space,
        user=ext_user.user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
        origin=Membership.Origin.SYNC,
    )

    out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        ext_user.external_user_id,
        stdout=out,
    )
    output = out.getvalue()
    assert "- 2 sync membership(s) removed." in output

    prog_membership.refresh_from_db()
    assert prog_membership.state == Membership.State.REMOVED
    assert prog_membership.role == Membership.Role.MEMBER
    assert prog_membership.removed_at is not None
    assert prog_membership.updated_at is not None


@pytest.mark.django_db
def test_purge_archives_orphaned_program_space_and_reconciles_shared_program(
    connector: Connector, connector_hierarchy: dict[str, Any]
) -> None:
    """A purge archives a program space left with no courses, and drops the purged members from
    a program that still has courses from another connector."""
    ext_user = connector_hierarchy["external_user"]
    course = connector_hierarchy["course"]
    other_connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Other LMS",
        login_provider=connector.login_provider,
        base_url="https://other-lms.example.edu",
        client_id="other-client",
        client_secret_env=connector.client_secret_env,
    )
    other_course = Course.objects.create(
        connector=other_connector, external_id="other-course", tracked=True
    )

    orphan_space = Organization.objects.create(
        name="Orphan Program",
        slug="orphan-program",
        created_by=ext_user.user,
        kind=Organization.Kind.COURSE_SPACE,
    )
    orphan = Program.objects.create(name="Orphan", space=orphan_space)
    orphan.courses.add(course)

    shared_space = Organization.objects.create(
        name="Shared Program",
        slug="shared-program",
        created_by=ext_user.user,
        kind=Organization.Kind.COURSE_SPACE,
    )
    shared = Program.objects.create(name="Shared", space=shared_space)
    shared.courses.add(course, other_course)
    Membership.objects.create(
        organization=shared_space,
        user=ext_user.user,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.SYNC,
    )

    call_command("engage_connector_purge", str(connector.id), stdout=io.StringIO())

    orphan_space.refresh_from_db()
    shared_space.refresh_from_db()
    assert orphan_space.status == Organization.Status.ARCHIVED
    assert shared_space.status == Organization.Status.ACTIVE
    assert (
        Membership.objects.get(organization=shared_space, user=ext_user.user).state
        == Membership.State.REMOVED
    )
    assert not ExternalUser.objects.filter(connector=connector).exists()


@pytest.mark.django_db
def test_course_data_endpoint_shows_own_mirror_data_without_lms_identifiers(
    connector: Connector, connector_hierarchy: dict[str, Any], test_user: User
) -> None:
    """GET /api/v1/me/course-data/ lists the caller's courses and groups, with no LMS ids."""
    from rest_framework.test import APIClient

    ext_user = connector_hierarchy["external_user"]
    client = APIClient()
    assert client.get("/api/v1/me/course-data/").status_code in (401, 403)

    client.force_authenticate(user=test_user)
    response = client.get("/api/v1/me/course-data/")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["title"] == connector_hierarchy["course"].title
    assert body[0]["role"] == "learner"
    assert body[0]["is_active"] is True
    assert "synced_at" in body[0]
    assert set(body[0]) == {
        "course_id",
        "title",
        "role",
        "is_active",
        "synced_at",
        "groups",
    }

    raw = response.content.decode()
    assert ext_user.external_user_id not in raw
    assert ext_user.username not in raw
    assert connector_hierarchy["course"].external_id not in raw


@pytest.mark.django_db
def test_forget_purges_connector_ags_jobs_and_preserves_unrelated_registrations(
    connector: Connector, connector_hierarchy: dict[str, Any], test_user: User
) -> None:
    """engage_forget_lms_user counts AGS jobs in dry-run and deletes only this connector's."""
    from datetime import timedelta

    from django.utils import timezone

    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client-a",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])

    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-a")
    ctx = LTIContext.objects.create(deployment=dep, context_id="ctx-a", title="Course A")
    course = connector_hierarchy["course"]
    course.lti_context = ctx
    course.save(update_fields=["lti_context"])

    now = timezone.now()
    event = Event.objects.create(
        organization=connector_hierarchy["course_space"],
        creator=test_user,
        title="Lab 1",
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=1),
        status=Event.Status.PUBLISHED,
    )
    item = EventLineItem.objects.create(
        event=event,
        context=ctx,
        resource_link_id="rl-a",
        lineitem_url="https://lms.example.edu/lineitems/1",
    )
    job = AgsScoreJob.objects.create(
        line_item=item,
        user=test_user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
    )

    other_reg = LTIRegistration.objects.create(
        issuer="https://other.example.edu",
        client_id="lti-client-b",
        auth_login_url="https://other.example.edu/auth",
        auth_token_url="https://other.example.edu/token",
        platform_jwks_url="https://other.example.edu/jwks",
    )
    other_dep = LTIDeployment.objects.create(registration=other_reg, deployment_id="dep-b")
    other_ctx = LTIContext.objects.create(
        deployment=other_dep, context_id="ctx-b", title="Course B"
    )
    other_org = Organization.objects.create(
        name="Other Course",
        slug="other-course",
        created_by=test_user,
        kind=Organization.Kind.COURSE_SPACE,
    )
    other_event = Event.objects.create(
        organization=other_org,
        creator=test_user,
        title="Other Event",
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=1),
        status=Event.Status.PUBLISHED,
    )
    other_item = EventLineItem.objects.create(
        event=other_event,
        context=other_ctx,
        resource_link_id="rl-b",
        lineitem_url="https://other.example.edu/lineitems/2",
    )
    other_job = AgsScoreJob.objects.create(
        line_item=other_item,
        user=test_user,
        target_state=AgsScoreJob.TargetState.PRESENT,
        event_timestamp=now,
    )

    ext_user = connector_hierarchy["external_user"]
    dry_out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        ext_user.external_user_id,
        dry_run=True,
        stdout=dry_out,
    )
    assert "[DRY-RUN] AgsScoreJobs: 1 would be deleted." in dry_out.getvalue()
    assert AgsScoreJob.objects.filter(pk=job.pk).exists()
    assert AgsScoreJob.objects.filter(pk=other_job.pk).exists()

    exec_out = io.StringIO()
    call_command(
        "engage_forget_lms_user",
        str(connector.id),
        ext_user.external_user_id,
        stdout=exec_out,
    )
    assert "- 1 AGS score job(s) deleted." in exec_out.getvalue()
    assert not AgsScoreJob.objects.filter(pk=job.pk).exists()
    assert AgsScoreJob.objects.filter(pk=other_job.pk).exists()
