"""Tests for course, group, and program spaces reconciliation and lifecycle."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters.base import RemoteCourse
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
from engage.connectors.services import (
    SpaceChanges,
    delete_program,
    reconcile_program_space,
    reconcile_spaces,
    save_program,
    sync_course,
)
from engage.events.models import Event
from engage.events.services import (
    can_view_event,
    create_event,
    publish_event,
    visible_events_for,
)
from engage.identity.models import LoginProvider
from engage.lti.models import LTIContext, LTIDeployment, LTIRegistration
from engage.organizations.models import Membership, OfficerTermRecord, Organization
from engage.organizations.services import (
    appoint_officer,
    archive_organization,
    create_organization,
    ensure_space,
    leave_membership,
    organization_is_visible_to,
    reconcile_space_memberships,
    remove_member,
    restore_membership,
    update_organization,
    visible_organizations_for,
)
from test_connectors_sync import FakeConnectorAdapter


@pytest.fixture
def login_provider(db: Any, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Fixture providing a LoginProvider."""
    monkeypatch.setenv("LMS_SECRET_ENV", "lms-test-secret")
    return LoginProvider.objects.create(
        kind="openedx",
        name="LMS Provider",
        base_url="https://lms.example.edu",
        client_id="oauth-client",
        client_secret_env="LMS_SECRET_ENV",
    )


@pytest.fixture
def connector(login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Fixture providing an enabled Connector with default space settings."""
    monkeypatch.setenv("ENGAGE_CONNECTOR_SECRET", "super-secret-token")
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test Open edX",
        login_provider=login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="connector-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
        sync_interval=datetime.timedelta(hours=6),
        auto_track_launched_courses=True,
        create_course_spaces=True,
        create_group_spaces=True,
        course_staff_manage_spaces=True,
    )


@pytest.fixture
def course(connector: Connector) -> Course:
    """Fixture providing a tracked Course."""
    return Course.objects.create(
        connector=connector,
        external_id="course-v1:Campus+CS101+2026_T1",
        title="Intro to CS",
        short_code="CS101",
        tracked=True,
    )


@pytest.fixture
def staff_user(db: Any) -> User:
    """Fixture providing a campus staff user."""
    return User.objects.create_user(
        email="staff@campus.edu",
        display_name="Campus Staff",
        is_staff=True,
    )


@pytest.mark.django_db
def test_ensure_space_course_attributes(course: Course) -> None:
    """Verify space creation on first sync with course_space kind and correct attributes."""
    space = ensure_space(course)

    assert space.kind == Organization.Kind.COURSE_SPACE
    assert space.visibility == Organization.Visibility.UNLISTED
    assert space.membership_policy == Organization.MembershipPolicy.CLOSED
    assert space.category == Organization.Category.ACADEMIC
    assert space.status == Organization.Status.ACTIVE
    assert space.slug.startswith("space-")
    assert len(space.slug) == 14  # 'space-' + 8 hex chars
    assert space.name == "Intro to CS"

    course.refresh_from_db()
    assert course.space == space


@pytest.mark.django_db
def test_ensure_space_naming_and_fallbacks(connector: Connector) -> None:
    """Verify name generation across Course, CourseGroup, and Program."""
    # Course with title
    c1 = Course.objects.create(
        connector=connector,
        external_id="c1",
        title="Physics 101",
        short_code="PHYS101",
    )
    s1 = ensure_space(c1)
    assert s1.name == "Physics 101"

    # Course with short_code only
    c2 = Course.objects.create(
        connector=connector,
        external_id="c2",
        title="",
        short_code="MATH201",
    )
    s2 = ensure_space(c2)
    assert s2.name == "MATH201"

    # Course with neither title nor short_code
    c3 = Course.objects.create(
        connector=connector,
        external_id="c3",
        title="",
        short_code="",
    )
    s3 = ensure_space(c3)
    assert s3.name == "Course Space c3"

    # CourseGroup
    grp = CourseGroup.objects.create(
        course=c1,
        kind=CourseGroup.Kind.COHORT,
        external_id="grp-1",
        name="Cohort Alpha",
    )
    s_grp = ensure_space(grp)
    assert s_grp.name == "PHYS101 · Cohort Alpha"

    # Program
    prog = Program.objects.create(name="Engineering Honours")
    s_prog = ensure_space(prog)
    assert s_prog.name == "Engineering Honours"


@pytest.mark.django_db
def test_ensure_space_fits_group_names_to_the_organization_limit(connector: Connector) -> None:
    """A group space name is "{prefix} · {group}", which can exceed the 255-character field."""
    long_code = "C" * 255
    course = Course.objects.create(
        connector=connector, external_id="long-code", title="", short_code=long_code
    )
    team_a = CourseGroup.objects.create(
        course=course, kind=CourseGroup.Kind.TEAM, external_id="team-a", name="Team Alpha"
    )
    team_b = CourseGroup.objects.create(
        course=course, kind=CourseGroup.Kind.TEAM, external_id="team-b", name="Team Beta"
    )

    # The course prefix gives way, so sibling groups keep distinct names.
    alpha = ensure_space(team_a)
    beta = ensure_space(team_b)
    assert len(alpha.name) == 255
    assert alpha.name.endswith(" · Team Alpha")
    assert beta.name.endswith(" · Team Beta")

    # A group name that alone exceeds the field is cut to it.
    long_group = CourseGroup.objects.create(
        course=course, kind=CourseGroup.Kind.TEAM, external_id="team-long", name="G" * 255
    )
    assert len(ensure_space(long_group).name) == 255


@pytest.mark.django_db
def test_ensure_space_does_not_reactivate_archived_space(course: Course) -> None:
    """Verify ensure_space does not reactivate an archived space even if the course is active."""
    space = ensure_space(course)
    space.status = Organization.Status.ARCHIVED
    space.save(update_fields=["status", "updated_at"])

    res = ensure_space(course)
    assert res.pk == space.pk
    assert res.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_reconcile_space_memberships_adds_linked_users(course: Course) -> None:
    """Verify reconcile_space_memberships adds linked users in active state."""
    space = ensure_space(course)
    user1 = User.objects.create_user(email="user1@example.edu")
    user2 = User.objects.create_user(email="user2@example.edu")

    desired = {
        user1.id: Membership.Role.MEMBER,
        user2.id: Membership.Role.OFFICER,
    }

    changes = reconcile_space_memberships(space, desired)
    assert changes.added == 2
    assert changes.untouched == 0

    m1 = Membership.objects.get(organization=space, user=user1)
    assert m1.role == Membership.Role.MEMBER
    assert m1.state == Membership.State.ACTIVE
    assert m1.origin == Membership.Origin.SYNC

    m2 = Membership.objects.get(organization=space, user=user2)
    assert m2.role == Membership.Role.OFFICER
    assert m2.state == Membership.State.ACTIVE
    assert m2.origin == Membership.Origin.SYNC


@pytest.mark.django_db
def test_sync_demotion_and_removal_keep_a_titleless_course_officer_seat(course: Course) -> None:
    """A course officer with no title keeps a past role when sync demotes or removes them."""
    space = ensure_space(course)
    demoted = User.objects.create_user(email="sync-demoted@example.edu")
    removed = User.objects.create_user(email="sync-removed@example.edu")
    reconcile_space_memberships(
        space, {demoted.id: Membership.Role.OFFICER, removed.id: Membership.Role.OFFICER}
    )

    reconcile_space_memberships(
        space, {demoted.id: Membership.Role.MEMBER, removed.id: Membership.Role.OFFICER}
    )
    assert OfficerTermRecord.objects.filter(user=demoted, organization=space).count() == 1

    reconcile_space_memberships(space, {demoted.id: Membership.Role.MEMBER})
    assert OfficerTermRecord.objects.filter(user=removed, organization=space).count() == 1


@pytest.mark.django_db
def test_reconcile_spaces_role_updates_learner_to_staff(
    connector: Connector, course: Course
) -> None:
    """Verify teaching staff gets officer role when enabled, and member when disabled."""
    u1 = User.objects.create_user(email="alice@example.edu")
    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="alice-ext", user=u1)
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=ext_u1,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    # 1. First reconcile as LEARNER
    changes1 = reconcile_spaces(course)
    assert changes1.added == 1
    m = Membership.objects.get(organization=course.space, user=u1)
    assert m.role == Membership.Role.MEMBER

    # 2. Upstream role changes to TEACHING_STAFF with course_staff_manage_spaces=True
    enrollment.role = Enrollment.Role.TEACHING_STAFF
    enrollment.save(update_fields=["role"])

    changes2 = reconcile_spaces(course)
    assert changes2.role_changed == 1
    m.refresh_from_db()
    assert m.role == Membership.Role.OFFICER

    # 3. Disable course_staff_manage_spaces: teaching staff should be MEMBER
    connector.course_staff_manage_spaces = False
    connector.save(update_fields=["course_staff_manage_spaces"])
    course.refresh_from_db()

    changes3 = reconcile_spaces(course)
    assert changes3.role_changed == 1
    m.refresh_from_db()
    assert m.role == Membership.Role.MEMBER


@pytest.mark.django_db
def test_reconcile_spaces_removes_and_restores_membership(
    connector: Connector, course: Course
) -> None:
    """Verify deactivating and reactivating enrollment removes and restores membership."""
    u1 = User.objects.create_user(email="bob@example.edu")
    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="bob-ext", user=u1)
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=ext_u1,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    reconcile_spaces(course)
    m = Membership.objects.get(organization=course.space, user=u1)
    assert m.state == Membership.State.ACTIVE

    # Deactivate enrollment
    enrollment.is_active = False
    enrollment.save(update_fields=["is_active"])

    changes_rm = reconcile_spaces(course)
    assert changes_rm.removed == 1
    m.refresh_from_db()
    assert m.state == Membership.State.REMOVED
    assert m.role == Membership.Role.MEMBER

    # Reactivate enrollment
    enrollment.is_active = True
    enrollment.save(update_fields=["is_active"])

    changes_restore = reconcile_spaces(course)
    assert changes_restore.restored == 1
    m.refresh_from_db()
    assert m.state == Membership.State.ACTIVE


@pytest.mark.django_db
def test_reconcile_spaces_sticky_left(connector: Connector, course: Course) -> None:
    """Verify that a user who voluntarily leaves a course space is not re-added by sync."""
    u1 = User.objects.create_user(email="carol@example.edu")
    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="carol-ext", user=u1)
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=ext_u1,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    reconcile_spaces(course)
    m = Membership.objects.get(organization=course.space, user=u1)
    assert m.state == Membership.State.ACTIVE

    # Carol voluntarily leaves the space
    leave_membership(u1, m)
    m.refresh_from_db()
    assert m.state == Membership.State.LEFT

    # Subsequent sync must not re-add Carol
    changes = reconcile_spaces(course)
    assert changes.added == 0
    assert changes.restored == 0
    assert changes.untouched >= 1

    m.refresh_from_db()
    assert m.state == Membership.State.LEFT

    # When enrollment ends, sticky LEFT transitions to REMOVED
    enrollment.is_active = False
    enrollment.save(update_fields=["is_active"])

    changes_unenroll = reconcile_spaces(course)
    assert changes_unenroll.removed == 1
    m.refresh_from_db()
    assert m.state == Membership.State.REMOVED

    # When student re-enrolls, restore to ACTIVE
    enrollment.is_active = True
    enrollment.save(update_fields=["is_active"])

    changes_reenroll = reconcile_spaces(course)
    assert changes_reenroll.restored == 1
    m.refresh_from_db()
    assert m.state == Membership.State.ACTIVE


@pytest.mark.django_db
def test_reconcile_spaces_manual_override_preserved(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """Verify manual override by staff flips origin to manual and is preserved by sync."""
    u1 = User.objects.create_user(email="dan@example.edu")
    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="dan-ext", user=u1)
    Enrollment.objects.create(
        course=course,
        external_user=ext_u1,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    reconcile_spaces(course)
    m = Membership.objects.get(organization=course.space, user=u1)
    assert m.role == Membership.Role.MEMBER
    assert m.origin == Membership.Origin.SYNC

    # 1. Staff manually appoints Dan as officer
    appoint_officer(staff_user, m, title="Course Mentor")
    m.refresh_from_db()
    assert m.role == Membership.Role.OFFICER
    assert m.origin == Membership.Origin.MANUAL

    # Subsequent sync (where upstream enrollment is still LEARNER) does not demote Dan
    changes = reconcile_spaces(course)
    assert changes.role_changed == 0
    assert changes.untouched >= 1
    m.refresh_from_db()
    assert m.role == Membership.Role.OFFICER
    assert m.origin == Membership.Origin.MANUAL

    # 2. Staff removes Dan manually
    remove_member(staff_user, m)
    m.refresh_from_db()
    assert m.state == Membership.State.REMOVED
    assert m.origin == Membership.Origin.MANUAL

    # Subsequent sync (where Dan has an active upstream enrollment) does not restore Dan
    changes2 = reconcile_spaces(course)
    assert changes2.restored == 0
    assert changes2.untouched >= 1
    m.refresh_from_db()
    assert m.state == Membership.State.REMOVED


def _synced_officer_and_learner(
    connector: Connector, course: Course
) -> tuple[User, User, Membership, Membership]:
    """Sync one teaching-staff officer and one learner into the course space.

    Args:
        connector: Connector that owns the course.
        course: Tracked course whose space is reconciled.

    Returns:
        Tuple of (officer user, learner user, officer membership, learner membership).
    """
    teacher = User.objects.create_user(email="teacher@example.edu")
    learner = User.objects.create_user(email="learner@example.edu")
    teacher_ext = ExternalUser.objects.create(
        connector=connector, external_user_id="teacher-ext", user=teacher
    )
    learner_ext = ExternalUser.objects.create(
        connector=connector, external_user_id="learner-ext", user=learner
    )
    Enrollment.objects.create(
        course=course,
        external_user=teacher_ext,
        role=Enrollment.Role.TEACHING_STAFF,
        is_active=True,
    )
    learner_enrollment = Enrollment.objects.create(
        course=course,
        external_user=learner_ext,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )
    reconcile_spaces(course)
    officer_row = Membership.objects.get(organization=course.space, user=teacher)
    learner_row = Membership.objects.get(organization=course.space, user=learner)
    assert officer_row.role == Membership.Role.OFFICER
    assert learner_row.role == Membership.Role.MEMBER
    assert officer_row.origin == Membership.Origin.SYNC
    assert learner_row.origin == Membership.Origin.SYNC
    assert learner_enrollment.is_active
    return teacher, learner, officer_row, learner_row


@pytest.mark.django_db
def test_non_staff_officer_removal_keeps_sync_origin(connector: Connector, course: Course) -> None:
    """An officer who is not campus staff does not pin a synced row to manual.

    Only campus staff pin a row. A non-staff removal stays under sync, so the next reconcile
    applies the upstream enrolment again.
    """
    teacher, _, _, learner_row = _synced_officer_and_learner(connector, course)

    remove_member(teacher, learner_row)
    learner_row.refresh_from_db()
    assert learner_row.state == Membership.State.REMOVED
    assert learner_row.origin == Membership.Origin.SYNC

    changes = reconcile_spaces(course)
    assert changes.restored == 1
    learner_row.refresh_from_db()
    assert learner_row.state == Membership.State.ACTIVE
    assert learner_row.origin == Membership.Origin.SYNC


@pytest.mark.django_db
def test_non_staff_officer_restore_keeps_sync_origin(connector: Connector, course: Course) -> None:
    """An officer who is not campus staff restoring a synced row keeps it under sync."""
    teacher, learner, _, learner_row = _synced_officer_and_learner(connector, course)
    Enrollment.objects.filter(course=course, external_user__user=learner).update(is_active=False)
    reconcile_spaces(course)
    learner_row.refresh_from_db()
    assert learner_row.state == Membership.State.REMOVED
    assert learner_row.origin == Membership.Origin.SYNC

    restore_membership(teacher, learner_row)
    learner_row.refresh_from_db()
    assert learner_row.state == Membership.State.ACTIVE
    assert learner_row.origin == Membership.Origin.SYNC

    # Sync still owns the row: with the enrolment inactive, the next reconcile removes it again.
    changes = reconcile_spaces(course)
    assert changes.removed == 1
    learner_row.refresh_from_db()
    assert learner_row.state == Membership.State.REMOVED


@pytest.mark.django_db
def test_update_organization_guards_on_course_space(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """Verify guards prevent editing sync-managed properties while allowing description edits."""
    space = ensure_space(course)
    officer_user = User.objects.create_user(email="officer@example.edu")
    Membership.objects.create(
        organization=space,
        user=officer_user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )

    # 1. Forbidden fields raise ValidationError even for staff
    for field in ("name", "slug", "visibility", "membership_policy", "kind"):
        with pytest.raises(ValidationError, match="managed by sync and cannot be edited"):
            update_organization(staff_user, space, **{field: "new_value"})

    # 2. Allowed fields succeed for officer
    updated = update_organization(
        officer_user,
        space,
        description="Official course collaboration space",
        tagline="Learn and engage together",
        website_url="https://cs101.example.edu",
    )
    assert updated.description == "Official course collaboration space"
    assert updated.tagline == "Learn and engage together"
    assert updated.website_url == "https://cs101.example.edu"


@pytest.mark.django_db
def test_space_lifecycle_course_archive(connector: Connector, course: Course) -> None:
    """Verify course archiving archives its course space and group spaces."""
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.SECTION,
        external_id="sec-1",
        name="Section 1",
    )
    reconcile_spaces(course)
    course.refresh_from_db()
    group.refresh_from_db()

    assert course.space.status == Organization.Status.ACTIVE
    assert group.space.status == Organization.Status.ACTIVE

    # Archive the course
    course.status = Course.Status.ARCHIVED
    course.save(update_fields=["status", "updated_at"])

    changes = reconcile_spaces(course)
    assert changes == SpaceChanges()

    course.space.refresh_from_db()
    group.space.refresh_from_db()
    assert course.space.status == Organization.Status.ARCHIVED
    assert group.space.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_space_lifecycle_course_ends_at_expiry(connector: Connector, course: Course) -> None:
    """Verify course past ends_at + archive_after_days archives the space."""
    reconcile_spaces(course)
    assert course.space.status == Organization.Status.ACTIVE

    course.ends_at = timezone.now() - datetime.timedelta(days=181)
    course.save(update_fields=["ends_at", "updated_at"])

    reconcile_spaces(course)
    course.space.refresh_from_db()
    assert course.space.status == Organization.Status.ARCHIVED
    assert course.status == Course.Status.ARCHIVED


@pytest.mark.django_db
def test_space_lifecycle_group_deletion(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify removing a stale CourseGroup during sync archives its space."""
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="cohort-stale",
        name="Stale Cohort",
    )
    ensure_space(group)
    group.refresh_from_db()
    space = group.space
    assert space is not None
    assert space.status == Organization.Status.ACTIVE

    # Upstream snapshot now has no groups
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=[], groups=[])
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    sync_course(job)

    # Group must be deleted, space must be ARCHIVED
    assert not CourseGroup.objects.filter(pk=group.pk).exists()
    space.refresh_from_db()
    assert space.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_program_space_aggregates_multiple_courses(connector: Connector) -> None:
    """Verify program space aggregates members across courses and assigns MEMBER role."""
    c1 = Course.objects.create(
        connector=connector, external_id="prog-c1", title="Prog Course 1", tracked=True
    )
    c2 = Course.objects.create(
        connector=connector, external_id="prog-c2", title="Prog Course 2", tracked=True
    )

    program = Program.objects.create(name="AI Certificate")
    program.courses.add(c1, c2)

    u1 = User.objects.create_user(email="user1@example.edu")
    u2 = User.objects.create_user(email="user2@example.edu")
    u3 = User.objects.create_user(email="user3@example.edu")

    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="e1", user=u1)
    ext_u2 = ExternalUser.objects.create(connector=connector, external_user_id="e2", user=u2)
    ext_u3 = ExternalUser.objects.create(connector=connector, external_user_id="e3", user=u3)

    # u1 is teaching staff in c1
    Enrollment.objects.create(
        course=c1, external_user=ext_u1, role=Enrollment.Role.TEACHING_STAFF, is_active=True
    )
    # u2 is learner in c1 and c2
    Enrollment.objects.create(
        course=c1, external_user=ext_u2, role=Enrollment.Role.LEARNER, is_active=True
    )
    Enrollment.objects.create(
        course=c2, external_user=ext_u2, role=Enrollment.Role.LEARNER, is_active=True
    )
    # u3 is learner in c2
    Enrollment.objects.create(
        course=c2, external_user=ext_u3, role=Enrollment.Role.LEARNER, is_active=True
    )

    changes = reconcile_program_space(program)
    assert changes.added == 3

    program.refresh_from_db()
    space = program.space
    assert space is not None
    assert space.name == "AI Certificate"

    memberships = Membership.objects.filter(organization=space)
    assert memberships.count() == 3
    # All program members must be ordinary MEMBER, even teaching staff
    assert all(m.role == Membership.Role.MEMBER for m in memberships)


@pytest.mark.django_db
def test_course_space_and_event_visibility(course: Course) -> None:
    """Verify non-members cannot see unlisted course spaces or member-only events."""
    space = ensure_space(course)
    officer_user = User.objects.create_user(email="instructor@example.edu")
    member_user = User.objects.create_user(email="member@example.edu")
    non_member = User.objects.create_user(email="outsider@example.edu")

    Membership.objects.create(
        organization=space,
        user=officer_user,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
    )
    Membership.objects.create(
        organization=space,
        user=member_user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )

    # 1. Organization visibility
    assert space in visible_organizations_for(member_user)
    assert space not in visible_organizations_for(non_member)
    assert organization_is_visible_to(member_user, space) is True
    assert organization_is_visible_to(non_member, space) is False

    # 2. Member-only event visibility
    now = timezone.now()
    draft = create_event(
        officer_user,
        space,
        title="Midterm Review Session",
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
        audience=Event.Audience.MEMBER,
    )
    event = publish_event(officer_user, draft)

    assert event in visible_events_for(member_user)
    assert event not in visible_events_for(non_member)
    assert can_view_event(member_user, event) is True
    assert can_view_event(non_member, event) is False


@pytest.mark.django_db
def test_course_space_constant_queries(connector: Connector) -> None:
    """Verify reconcile_spaces query count is constant regardless of membership count."""
    c1 = Course.objects.create(connector=connector, external_id="perf-c1", tracked=True)
    c2 = Course.objects.create(connector=connector, external_id="perf-c2", tracked=True)

    # Course 1: 10 enrollments
    for i in range(10):
        u = User.objects.create_user(email=f"perf1_{i}@example.edu")
        eu = ExternalUser.objects.create(
            connector=connector, external_user_id=f"perf1_eu_{i}", user=u
        )
        Enrollment.objects.create(
            course=c1, external_user=eu, role=Enrollment.Role.LEARNER, is_active=True
        )

    # Course 2: 40 enrollments. SQLite caps a bulk insert at 999 parameters, and Membership has 21
    # columns, so 50 rows would take two INSERT statements there. 40 rows stay in one batch on
    # SQLite, and a per-row query would still show up as 30 extra queries.
    for i in range(40):
        u = User.objects.create_user(email=f"perf2_{i}@example.edu")
        eu = ExternalUser.objects.create(
            connector=connector, external_user_id=f"perf2_eu_{i}", user=u
        )
        Enrollment.objects.create(
            course=c2, external_user=eu, role=Enrollment.Role.LEARNER, is_active=True
        )

    # Prime space creation for both courses
    ensure_space(c1)
    ensure_space(c2)

    with CaptureQueriesContext(connection) as ctx_10:
        reconcile_spaces(c1)
    queries_10 = len(ctx_10)

    with CaptureQueriesContext(connection) as ctx_50:
        reconcile_spaces(c2)
    queries_50 = len(ctx_50)

    assert queries_10 == queries_50, (
        f"Query count must be constant: 10 enrollments took {queries_10}, 50 took {queries_50}"
    )


@pytest.mark.django_db
def test_reconcile_spaces_links_lti_context(connector: Connector, course: Course) -> None:
    """Verify reconcile_spaces links matching LTIContext if course.lti_context is None."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = registration
    connector.save(update_fields=["registration"])

    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="dep-1",
    )
    lti_ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id=course.external_id,
        title="LTI Course Context",
    )

    assert course.lti_context is None
    reconcile_spaces(course)
    course.refresh_from_db()
    assert course.lti_context == lti_ctx


@pytest.mark.django_db
def test_staff_archived_space_not_reactivated_and_memberships_not_reconciled(
    connector: Connector, course: Course
) -> None:
    """Verify staff-archived course space is NOT reactivated by sync.

    Also verifies that memberships are not reconciled for archived spaces.
    """
    u1 = User.objects.create_user(email="alice@example.edu")
    u2 = User.objects.create_user(email="bob@example.edu")
    ext_u1 = ExternalUser.objects.create(connector=connector, external_user_id="e1", user=u1)
    ext_u2 = ExternalUser.objects.create(connector=connector, external_user_id="e2", user=u2)

    Enrollment.objects.create(
        course=course, external_user=ext_u1, role=Enrollment.Role.LEARNER, is_active=True
    )
    reconcile_spaces(course)

    space = course.space
    assert space is not None
    assert space.status == Organization.Status.ACTIVE
    assert Membership.objects.filter(
        organization=space, user=u1, state=Membership.State.ACTIVE
    ).exists()

    # Staff archives the space
    space.status = Organization.Status.ARCHIVED
    space.save(update_fields=["status", "updated_at"])

    # Now a new enrollment is added for bob
    Enrollment.objects.create(
        course=course, external_user=ext_u2, role=Enrollment.Role.LEARNER, is_active=True
    )

    # Next sync should not reactivate space and should not reconcile memberships
    changes = reconcile_spaces(course)
    assert changes.added == 0
    assert changes.restored == 0

    space.refresh_from_db()
    assert space.status == Organization.Status.ARCHIVED
    assert not Membership.objects.filter(organization=space, user=u2).exists()

    # Verify group space archiving behavior as well
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.SECTION,
        external_id="sec-archived",
        name="Section Archived",
    )
    ensure_space(group)
    group.refresh_from_db()
    assert group.space is not None
    assert group.space.status == Organization.Status.ACTIVE

    # Staff archives group space
    group.space.status = Organization.Status.ARCHIVED
    group.space.save(update_fields=["status", "updated_at"])

    # Add enrollment to group
    e2 = Enrollment.objects.get(course=course, external_user=ext_u2)
    CourseGroupMembership.objects.create(group=group, enrollment=e2)

    changes2 = reconcile_spaces(course)
    assert changes2.added == 0
    group.space.refresh_from_db()
    assert group.space.status == Organization.Status.ARCHIVED
    assert not Membership.objects.filter(organization=group.space, user=u2).exists()


@pytest.mark.django_db
def test_reconcile_spaces_lti_context_already_claimed(connector: Connector, course: Course) -> None:
    """Verify reconcile_spaces does not claim an LTIContext already attached to another course."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage-lti-2",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = registration
    connector.save(update_fields=["registration"])

    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="dep-2",
    )
    lti_ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id=course.external_id,
        title="LTI Course Context 2",
    )

    # Another course already linked to this context
    other_course = Course.objects.create(
        connector=connector,
        external_id="other-course-ext",
        lti_context=lti_ctx,
    )
    assert other_course.lti_context == lti_ctx

    # reconcile_spaces on course should not crash and should not steal or overwrite lti_context
    reconcile_spaces(course)
    course.refresh_from_db()
    assert course.lti_context is None


@pytest.mark.django_db
def test_course_space_admin_saves_without_tripping_sync_guard(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """Saving a course space's description in admin succeeds; sync-owned fields are read-only."""
    from django.contrib.admin.sites import AdminSite
    from django.forms.models import model_to_dict
    from django.test import RequestFactory

    from engage.organizations.admin import OrganizationAdmin

    space = ensure_space(course)
    model_admin = OrganizationAdmin(Organization, AdminSite())
    request = RequestFactory().post("/admin/")
    request.user = staff_user

    readonly = set(model_admin.get_readonly_fields(request, space))
    assert {"name", "slug", "visibility", "membership_policy", "kind"} <= readonly

    data = model_to_dict(space)
    data["description"] = "Week 1 notes"
    form = model_admin.get_form(request, space)(data=data, instance=space)
    assert form.is_valid(), form.errors
    model_admin.save_model(request, space, form, change=True)

    space.refresh_from_db()
    assert space.description == "Week 1 notes"


@pytest.mark.django_db
def test_program_save_creates_and_renames_space_without_enrolment_change(
    staff_user: User,
) -> None:
    """Saving a program creates its space at once and renames the space when the name changes."""
    from types import SimpleNamespace

    from django.contrib.admin.sites import AdminSite
    from django.test import RequestFactory

    from engage.connectors.admin import ProgramAdmin

    program = Program.objects.create(name="Pathway A")
    request = RequestFactory().post("/admin/")
    request.user = staff_user
    model_admin = ProgramAdmin(Program, AdminSite())

    model_admin.save_related(
        request, SimpleNamespace(instance=program, save_m2m=lambda: None), [], change=False
    )
    program.refresh_from_db()
    assert program.space_id is not None

    program.name = "Pathway B"
    program.save()
    model_admin.save_related(
        request, SimpleNamespace(instance=program, save_m2m=lambda: None), [], change=True
    )
    assert Organization.objects.get(pk=program.space_id).name == "Pathway B"


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["service", "admin_delete_model", "admin_delete_queryset"])
def test_deleting_program_archives_its_space(staff_user: User, path: str) -> None:
    """Deleting a program archives its space on the service and on both admin delete paths."""
    from django.contrib.admin.sites import AdminSite
    from django.test import RequestFactory

    from engage.connectors.admin import ProgramAdmin

    program = Program.objects.create(name=f"Pathway {path}")
    save_program(program)
    program.refresh_from_db()
    space_pk = program.space_id
    assert space_pk is not None

    if path == "service":
        delete_program(program)
    else:
        request = RequestFactory().post("/admin/")
        request.user = staff_user
        model_admin = ProgramAdmin(Program, AdminSite())
        if path == "admin_delete_model":
            model_admin.delete_model(request, program)
        else:
            model_admin.delete_queryset(request, Program.objects.filter(pk=program.pk))

    assert not Program.objects.filter(pk=program.pk).exists()
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ARCHIVED


@pytest.mark.django_db(transaction=True)
def test_postgres_reconcile_and_leave_do_not_deadlock_and_leave_stays_sticky(
    connector: Connector, course: Course, race: Any
) -> None:
    """A reconcile racing a user leaving never deadlocks, and the leave is not undone."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    space = ensure_space(course)
    user = User.objects.create_user(email="race-leaver@example.edu")
    ext = ExternalUser.objects.create(connector=connector, external_user_id="race-eu", user=user)
    Enrollment.objects.create(
        course=course, external_user=ext, role=Enrollment.Role.LEARNER, is_active=True
    )
    reconcile_spaces(course)

    def reconcile() -> None:
        reconcile_spaces(Course.objects.get(pk=course.pk))

    def leave() -> None:
        leave_membership(user, Membership.objects.get(organization_id=space.pk, user=user))

    outcomes = race(reconcile, leave)

    assert outcomes == [None, None]
    membership = Membership.objects.get(organization_id=space.pk, user=user)
    assert membership.state == Membership.State.LEFT


@pytest.mark.django_db(transaction=True)
def test_postgres_reconcile_query_count_is_constant_for_10_and_2000_members(
    connector: Connector,
) -> None:
    """PostgreSQL: reconcile takes the same number of statements for 10 and for 2,000 members."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL: SQLite splits bulk writes by its parameter limit")
    counts: dict[str, int] = {}
    for label, size in (("small", 10), ("large", 2000)):
        target = Course.objects.create(
            connector=connector, external_id=f"perf-{label}", tracked=True
        )
        for i in range(size):
            user = User.objects.create_user(email=f"perf-{label}-{i}@example.edu")
            ext = ExternalUser.objects.create(
                connector=connector, external_user_id=f"perf-{label}-eu-{i}", user=user
            )
            Enrollment.objects.create(
                course=target, external_user=ext, role=Enrollment.Role.LEARNER, is_active=True
            )
        ensure_space(target)
        with CaptureQueriesContext(connection) as captured:
            reconcile_spaces(target)
        counts[label] = len(captured)

    assert counts["small"] == counts["large"], counts


@pytest.mark.django_db
def test_course_space_events_default_to_members_and_clubs_to_campus(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """An event created in a course space defaults to member audience; a club's to campus."""
    from engage.events.models import Event
    from engage.events.services import create_event
    from engage.organizations.services import create_organization

    now = timezone.now()
    space = ensure_space(course)
    club = create_organization(staff_user, slug="club-default", name="Club", kind="club")
    kwargs: dict[str, Any] = {
        "title": "Session",
        "starts_at": now + datetime.timedelta(days=1),
        "ends_at": now + datetime.timedelta(days=1, hours=1),
    }

    space_event = create_event(staff_user, space, **kwargs)
    club_event = create_event(staff_user, club, **kwargs)
    explicit = create_event(staff_user, space, audience=Event.Audience.CAMPUS, **kwargs)

    assert space_event.audience == Event.Audience.MEMBER
    assert club_event.audience == Event.Audience.CAMPUS
    assert explicit.audience == Event.Audience.CAMPUS


@pytest.mark.django_db
def test_organization_payloads_expose_kind_and_the_linked_course(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """Club and course-space payloads carry kind; a course space detail names its synced course."""
    from rest_framework.test import APIClient

    from test_api import auth_header_for_user

    space = ensure_space(course)
    club = create_organization(staff_user, slug="chess-club", name="Chess Club")
    member = User.objects.create_user(email="kind-member@example.edu")
    for org in (space, club):
        Membership.objects.create(
            organization=org,
            user=member,
            role=Membership.Role.MEMBER,
            state=Membership.State.ACTIVE,
        )
    headers = auth_header_for_user(member)
    client = APIClient()

    space_detail = client.get(f"/api/v1/organizations/{space.slug}/", **headers).json()
    assert space_detail["kind"] == "course_space"
    assert space_detail["course"] == {
        "id": str(course.pk),
        "title": course.title,
        "code": course.short_code,
    }

    club_detail = client.get("/api/v1/organizations/chess-club/", **headers).json()
    assert club_detail["kind"] == "club"
    assert club_detail["course"] is None

    listing = client.get("/api/v1/organizations/", **headers).json()["results"]
    assert {row["slug"]: row["kind"] for row in listing} == {
        space.slug: "course_space",
        "chess-club": "club",
    }
    assert all("course" not in row for row in listing)


@pytest.mark.django_db
def test_auth_me_names_the_course_space_only_for_viewers_who_can_see_it(
    connector: Connector, course: Course
) -> None:
    """A launch context names its course's space to members, and not to outsiders."""
    from rest_framework.test import APIClient

    from test_api import auth_header_for_user

    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = registration
    connector.save(update_fields=["registration"])
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")
    lti_ctx = LTIContext.objects.create(deployment=deployment, context_id=course.external_id)
    space = ensure_space(course)
    reconcile_spaces(course)

    member = User.objects.create_user(email="ctx-member@example.edu")
    Membership.objects.create(
        organization=space,
        user=member,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    outsider = User.objects.create_user(email="ctx-outsider@example.edu")
    client = APIClient()

    member_me = client.get(
        "/api/v1/auth/me/", **auth_header_for_user(member, context=lti_ctx)
    ).json()
    assert member_me["contexts"][0]["course_space"] == {
        "id": str(space.pk),
        "slug": space.slug,
        "name": space.name,
    }

    outsider_me = client.get(
        "/api/v1/auth/me/", **auth_header_for_user(outsider, context=lti_ctx)
    ).json()
    assert outsider_me["contexts"][0]["course_space"] is None


@pytest.mark.django_db
def test_course_space_and_its_event_open_under_the_course_context(
    connector: Connector, course: Course
) -> None:
    """The hero's Open space and Next event links resolve under the context for members only.

    The space is linked to the context through its course, not through a ContextOrganization
    row, so a context-scoped detail request must still find it.
    """
    from rest_framework.test import APIClient

    from test_api import auth_header_for_user

    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage-lti",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = registration
    connector.save(update_fields=["registration"])
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")
    lti_ctx = LTIContext.objects.create(deployment=deployment, context_id=course.external_id)
    space = ensure_space(course)
    reconcile_spaces(course)

    officer = User.objects.create_user(email="space-officer@example.edu", is_staff=True)
    starts_at = timezone.now() + datetime.timedelta(days=3)
    lab = publish_event(
        officer,
        create_event(
            officer,
            space,
            title="Robotics Lab 1",
            starts_at=starts_at,
            ends_at=starts_at + datetime.timedelta(hours=2),
        ),
    )

    member = User.objects.create_user(email="space-member@example.edu")
    Membership.objects.create(
        organization=space,
        user=member,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    outsider = User.objects.create_user(email="space-outsider@example.edu")
    client = APIClient()

    member_headers = auth_header_for_user(member, context=lti_ctx)
    space_url = f"/api/v1/organizations/{space.slug}/?context={lti_ctx.pk}"
    event_url = f"/api/v1/events/{lab.pk}/?context={lti_ctx.pk}"
    assert client.get(space_url, **member_headers).status_code == 200
    assert client.get(event_url, **member_headers).status_code == 200

    outsider_headers = auth_header_for_user(outsider, context=lti_ctx)
    assert client.get(space_url, **outsider_headers).status_code == 404
    assert client.get(event_url, **outsider_headers).status_code == 404


@pytest.mark.django_db
def test_only_the_course_s_own_teaching_staff_read_its_report(
    connector: Connector, course: Course, staff_user: User
) -> None:
    """Teaching staff read the report, its CSV files and the summary until they leave the course."""
    from rest_framework.test import APIClient

    teacher, learner, _, _ = _synced_officer_and_learner(connector, course)
    other = Course.objects.create(
        connector=connector,
        external_id="course-v1:Campus+CS102+2026_T1",
        title="Data Structures",
        tracked=True,
    )
    Enrollment.objects.create(
        course=other,
        external_user=ExternalUser.objects.get(user=learner),
        role=Enrollment.Role.TEACHING_STAFF,
        is_active=True,
    )
    reconcile_spaces(other)
    assert course.space is not None
    report = f"/api/v1/reports/organizations/{course.space.pk}/"
    client = APIClient()

    def statuses(user: User) -> set[int]:
        client.force_authenticate(user=user)
        return {
            client.get(url).status_code
            for url in (
                report,
                f"{report}?format=csv&table=series",
                f"{report}?format=csv&table=events",
                f"/api/v1/courses/{course.pk}/attendance-summary/",
            )
        }

    assert statuses(teacher) == {200}
    assert statuses(staff_user) == {200}
    # A learner here, who teaches another course.
    assert statuses(learner) == {403}

    Enrollment.objects.filter(course=course, external_user__user=teacher).update(is_active=False)
    reconcile_spaces(course)
    assert statuses(teacher) == {403}


@pytest.mark.django_db
def test_auth_me_lists_only_active_officer_roles_in_active_organizations(
    staff_user: User,
) -> None:
    """manages_organizations holds active officer roles in active organizations, by name."""
    from rest_framework.test import APIClient

    from test_api import auth_header_for_user

    officer = User.objects.create_user(email="manager-me@example.edu")
    chess = create_organization(staff_user, slug="chess-me", name="Chess")
    robotics = create_organization(staff_user, slug="robotics-me", name="Robotics")
    retired = create_organization(staff_user, slug="retired-me", name="Retired")
    member_only = create_organization(staff_user, slug="member-me", name="Member Only")
    for org, role in (
        (chess, Membership.Role.OFFICER),
        (robotics, Membership.Role.OFFICER),
        (retired, Membership.Role.OFFICER),
        (member_only, Membership.Role.MEMBER),
    ):
        Membership.objects.create(
            organization=org, user=officer, role=role, state=Membership.State.ACTIVE
        )
    archive_organization(staff_user, retired)

    me = APIClient().get("/api/v1/auth/me/", **auth_header_for_user(officer)).json()

    assert me["manages_organizations"] == [
        {"id": str(chess.pk), "slug": "chess-me", "name": "Chess"},
        {"id": str(robotics.pk), "slug": "robotics-me", "name": "Robotics"},
    ]


@pytest.mark.django_db
def test_former_member_of_a_course_space_retrieves_it_with_status_left(
    connector: Connector, course: Course
) -> None:
    """After leaving, the space still opens for its former member, who sees status left.

    The list and the events stay hidden, so the detail is the only read the leaver gets.
    """
    from rest_framework.test import APIClient

    from test_api import auth_header_for_user

    space = ensure_space(course)
    leaver = User.objects.create_user(email="former-member@example.edu")
    Enrollment.objects.create(
        course=course,
        external_user=ExternalUser.objects.create(
            connector=connector, external_user_id="former-eu", user=leaver
        ),
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )
    reconcile_spaces(course)
    membership = Membership.objects.get(organization=space, user=leaver)
    leave_membership(leaver, membership)

    client = APIClient()
    headers = auth_header_for_user(leaver)
    detail = client.get(f"/api/v1/organizations/{space.slug}/", **headers)
    assert detail.status_code == 200
    assert detail.json()["membership_status"] == "left"
    assert detail.json()["is_member"] is False

    listing = client.get("/api/v1/organizations/", **headers).json()["results"]
    assert space.slug not in {row["slug"] for row in listing}


@pytest.mark.django_db(transaction=True)
def test_postgres_reconcile_racing_a_leave_never_readds_the_leaver(
    connector: Connector, course: Course, race: Any
) -> None:
    """Ten times over: a reconcile racing a leave ends LEFT, and a later sync keeps them out."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    space = ensure_space(course)
    leavers: list[User] = []
    for i in range(10):
        user = User.objects.create_user(email=f"race-leaver-{i}@example.edu")
        ext = ExternalUser.objects.create(
            connector=connector, external_user_id=f"race-leaver-eu-{i}", user=user
        )
        Enrollment.objects.create(
            course=course, external_user=ext, role=Enrollment.Role.LEARNER, is_active=True
        )
        leavers.append(user)
    reconcile_spaces(course)

    for user in leavers:

        def reconcile() -> None:
            reconcile_spaces(Course.objects.get(pk=course.pk))

        def leave(member: User = user) -> None:
            leave_membership(member, Membership.objects.get(organization_id=space.pk, user=member))

        assert race(reconcile, leave) == [None, None]

    changes = reconcile_spaces(course)

    assert changes.added == 0
    assert changes.restored == 0
    states = set(
        Membership.objects.filter(organization_id=space.pk, user__in=leavers).values_list(
            "state", flat=True
        )
    )
    assert states == {Membership.State.LEFT}


@pytest.mark.django_db
def test_ensure_space_adopts_a_space_created_after_the_owner_was_loaded(
    connector: Connector,
) -> None:
    """A stale in-memory program must not create a second space when one already exists."""
    program = Program.objects.create(name="Late Link")
    loaded_earlier = Program.objects.get(pk=program.pk)
    linked = ensure_space(program)
    spaces_before = Organization.objects.count()

    adopted = ensure_space(loaded_earlier)

    assert adopted.pk == linked.pk
    assert Organization.objects.count() == spaces_before


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_space_creation_for_one_program_creates_one_space(
    race: Any,
) -> None:
    """PostgreSQL: two creators holding the same stale program create exactly one space."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    program = Program.objects.create(name="Racing Pathway")
    copies = [Program.objects.get(pk=program.pk) for _ in range(2)]
    spaces_before = Organization.objects.count()

    outcomes = race(*[lambda copy=copy: ensure_space(copy) for copy in copies])

    assert outcomes == [None, None]
    assert Organization.objects.count() - spaces_before == 1
    program.refresh_from_db()
    assert program.space_id is not None


@pytest.mark.django_db
def test_program_admin_save_does_not_clear_a_space_created_after_the_form_loaded(
    staff_user: User,
) -> None:
    """The admin's full-row save must not write back a stale empty space link."""
    from django.contrib.admin.sites import AdminSite
    from django.test import RequestFactory

    from engage.connectors.admin import ProgramAdmin

    program = Program.objects.create(name="Admin Race")
    loaded_by_form = Program.objects.get(pk=program.pk)
    linked_by_job = ensure_space(program)
    request = RequestFactory().post("/admin/")
    request.user = staff_user

    ProgramAdmin(Program, AdminSite()).save_model(request, loaded_by_form, None, True)

    program.refresh_from_db()
    assert program.space_id == linked_by_job.pk
