"""Tests for connectors app models, constraints, admin protections, and secret masking."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.admin import (
    ConnectorAdmin,
    CourseAdmin,
    CourseGroupAdmin,
    CourseGroupMembershipAdmin,
    EnrollmentAdmin,
    ExternalUserAdmin,
    SyncJobAdmin,
)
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
from engage.identity.models import LoginProvider


@pytest.fixture
def test_login_provider(db: Any) -> LoginProvider:
    """Fixture providing a test LoginProvider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="LMS Auth Provider",
        base_url="https://lms.example.edu",
        client_id="lms-oauth-client",
        client_secret_env="LMS_OAUTH_CLIENT_SECRET",
    )


@pytest.fixture
def connector(test_login_provider: LoginProvider) -> Connector:
    """Fixture providing a test Connector."""
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Main Campus LMS",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="engage-connector-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
        sync_interval=datetime.timedelta(hours=6),
    )


@pytest.fixture
def course(connector: Connector) -> Course:
    """Fixture providing a test Course."""
    return Course.objects.create(
        connector=connector,
        external_id="course-v1:Campus+CS101+2026_T1",
        title="Introduction to Computer Science",
        short_code="CS101",
        tracked=True,
    )


@pytest.mark.django_db
def test_connector_creation_and_defaults(connector: Connector) -> None:
    """Verify connector default values and field persistence."""
    assert connector.kind == Connector.Kind.OPENEDX
    assert connector.enabled is True
    assert connector.auto_track_launched_courses is True
    assert connector.create_course_spaces is True
    assert connector.create_group_spaces is True
    assert connector.course_staff_manage_spaces is True
    assert connector.sync_interval == datetime.timedelta(hours=6)


@pytest.mark.django_db
def test_connector_secret_property(connector: Connector, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify client_secret reads from the designated environment variable."""
    monkeypatch.delenv(connector.client_secret_env, raising=False)
    assert connector.client_secret == ""

    monkeypatch.setenv(connector.client_secret_env, "super-secret-token-12345")
    assert connector.client_secret == "super-secret-token-12345"


@pytest.mark.django_db
def test_connector_secret_masking(connector: Connector, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that secret values and sensitive keys never leak in repr or str."""
    raw_secret = "sensitive-upstream-secret-value-xyz"
    monkeypatch.setenv(connector.client_secret_env, raw_secret)

    str_repr = str(connector)
    repr_repr = repr(connector)

    assert raw_secret not in str_repr
    assert raw_secret not in repr_repr
    assert connector.client_secret_env not in repr_repr

    # Verify ConnectorAdmin fields never expose client_secret
    connector_admin = ConnectorAdmin(Connector, admin.site)
    for fieldset in connector_admin.fieldsets or ():
        fields = fieldset[1].get("fields", ())
        assert "client_secret" not in fields
    assert "client_secret" not in connector_admin.list_display
    assert "client_secret" not in connector_admin.readonly_fields


@pytest.mark.django_db
def test_connector_clean_url_and_env_validation(connector: Connector) -> None:
    """Verify URL trailing slash normalization and env variable restrictions."""
    connector.base_url = "https://lms.example.edu///"
    connector.internal_base_url = "http://lms:8000///"
    connector.clean()
    assert connector.base_url == "https://lms.example.edu"
    assert connector.internal_base_url == "http://lms:8000"

    # Restricted environment variable names and prefixes
    for blocked in (
        "DJANGO_SECRET_KEY",
        "DATABASE_URL",
        "SECRET_KEY",
        "POSTGRES_PASSWORD",
        "AWS_SECRET_KEY",
    ):
        connector.client_secret_env = blocked
        with pytest.raises(ValidationError):
            connector.clean()

    # Invalid characters in env variable name
    connector.client_secret_env = "invalid-lowercase-env!"
    with pytest.raises(ValidationError):
        connector.clean()

    # Valid env variable name is accepted
    connector.client_secret_env = "ENGAGE_OAUTH_CLIENT_SECRET"
    connector.clean()
    assert connector.client_secret_env == "ENGAGE_OAUTH_CLIENT_SECRET"


@pytest.mark.django_db
def test_connector_unique_constraint(connector: Connector) -> None:
    """Verify UniqueConstraint on (kind, base_url)."""
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Connector.objects.create(
                kind=connector.kind,
                base_url=connector.base_url,
                name="Duplicate LMS",
                login_provider=connector.login_provider,
                client_id="dup-client",
                client_secret_env="DUP_SECRET",
            )


@pytest.mark.django_db
def test_course_models_and_constraints(connector: Connector, course: Course) -> None:
    """Verify Course model relationships and unique constraint."""
    assert course.status == Course.Status.ACTIVE
    assert str(course) == f"Introduction to Computer Science ({connector.name})"

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Course.objects.create(
                connector=connector,
                external_id=course.external_id,
                title="Duplicate Course",
            )


@pytest.mark.django_db
def test_course_group_models_and_constraints(course: Course) -> None:
    """Verify CourseGroup model creation, cascades, and unique constraint."""
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="cohort-alpha",
        name="Alpha Cohort",
    )
    assert str(group) == f"Alpha Cohort [Cohort] ({course.short_code})"

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            CourseGroup.objects.create(
                course=course,
                kind=CourseGroup.Kind.COHORT,
                external_id="cohort-alpha",
                name="Duplicate Cohort",
            )


@pytest.mark.django_db
def test_external_user_models_and_constraints(connector: Connector) -> None:
    """Verify ExternalUser creation, username join key, and unique constraint."""
    user = User.objects.create_user(email="learner@example.edu")
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="lms-user-987",
        username="learner987",
        user=user,
        last_seen_at=timezone.now(),
    )
    assert str(ext_user) == f"ExternalUser lms-user-987 ({connector.name})"

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            ExternalUser.objects.create(
                connector=connector,
                external_user_id="lms-user-987",
                username="another_username",
            )

    # Deleting the linked Engage user unlinks the mirror row instead of blocking the delete
    user.delete()
    ext_user.refresh_from_db()
    assert ext_user.user_id is None


@pytest.mark.django_db
def test_enrollment_and_group_membership(connector: Connector, course: Course) -> None:
    """Verify Enrollment and CourseGroupMembership models and constraints."""
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="lms-learner-101",
        username="student101",
    )
    enrollment = Enrollment.objects.create(
        course=course,
        external_user=ext_user,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )
    assert str(enrollment) == f"lms-learner-101 in {course.short_code} (learner)"

    # Duplicate enrollment is prohibited
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Enrollment.objects.create(
                course=course,
                external_user=ext_user,
                role=Enrollment.Role.TEACHING_STAFF,
            )

    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.SECTION,
        external_id="sec-01",
        name="Section 01",
    )
    membership = CourseGroupMembership.objects.create(
        group=group,
        enrollment=enrollment,
    )
    assert str(membership) == f"GroupMembership {enrollment.id} in Section 01"

    # Duplicate group membership is prohibited
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            CourseGroupMembership.objects.create(
                group=group,
                enrollment=enrollment,
            )


@pytest.mark.django_db
def test_program_model(course: Course) -> None:
    """Verify Program aggregation and many-to-many course relation."""
    creator = User.objects.create_user(email="staff@campus.edu", is_staff=True)
    program = Program.objects.create(name="Computer Science Certificate", created_by=creator)
    program.courses.add(course)

    assert str(program) == "Computer Science Certificate"
    assert program.courses.count() == 1
    assert course.programs.first() == program


@pytest.mark.django_db
def test_sync_job_and_queued_dedupe_constraint(connector: Connector, course: Course) -> None:
    """Verify SyncJob queue lifecycle and queued deduplication constraint."""
    job1 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
    )
    assert str(job1) == f"SyncJob {job1.id} [{connector.name}:{course.short_code}] (queued)"

    # On backends supporting nulls_distinct=False (PostgreSQL >= 15),
    # duplicate queued jobs for the same target are rejected by database constraint.
    # On unsupported backends (SQLite), deduping is handled at service level (Milestone 6.4).
    if connection.features.supports_nulls_distinct_unique_constraints:
        with transaction.atomic():
            with pytest.raises(IntegrityError):
                SyncJob.objects.create(
                    connector=connector,
                    course=course,
                    reason=SyncJob.Reason.MANUAL,
                    status=SyncJob.Status.QUEUED,
                )

    # When first job transitions to running, a new queued job is allowed
    job1.status = SyncJob.Status.RUNNING
    job1.save()

    job2 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
    )
    assert job2.pk != job1.pk


@pytest.mark.django_db
def test_admin_permissions_and_read_only_protections() -> None:
    """Verify read-only protections on mirror models in Django admin."""
    rf = RequestFactory()
    request = rf.get("/admin/")

    course_admin = CourseAdmin(Course, admin.site)
    assert course_admin.has_add_permission(request) is False

    group_admin = CourseGroupAdmin(CourseGroup, admin.site)
    assert group_admin.has_add_permission(request) is False
    assert group_admin.has_change_permission(request) is False

    ext_user_admin = ExternalUserAdmin(ExternalUser, admin.site)
    assert ext_user_admin.has_add_permission(request) is False
    assert ext_user_admin.has_change_permission(request) is False

    enrollment_admin = EnrollmentAdmin(Enrollment, admin.site)
    assert enrollment_admin.has_add_permission(request) is False
    assert enrollment_admin.has_change_permission(request) is False

    group_membership_admin = CourseGroupMembershipAdmin(CourseGroupMembership, admin.site)
    assert group_membership_admin.has_add_permission(request) is False
    assert group_membership_admin.has_change_permission(request) is False

    sync_job_admin = SyncJobAdmin(SyncJob, admin.site)
    assert sync_job_admin.has_add_permission(request) is False
    assert sync_job_admin.has_change_permission(request) is False


@pytest.mark.django_db
def test_mirror_admins_refuse_delete_and_sync_now_queues_tracked_courses(
    connector: Connector, course: Course
) -> None:
    """Mirror rows cannot be deleted by hand; Sync now queues one manual job per course."""
    from django.contrib.admin.sites import AdminSite
    from django.contrib.messages.storage.fallback import FallbackStorage

    from engage.connectors.admin import ConnectorAdmin

    request = RequestFactory().get("/admin/")
    for model_admin_cls, model in (
        (CourseAdmin, Course),
        (CourseGroupAdmin, CourseGroup),
        (ExternalUserAdmin, ExternalUser),
        (EnrollmentAdmin, Enrollment),
        (CourseGroupMembershipAdmin, CourseGroupMembership),
    ):
        assert model_admin_cls(model, admin.site).has_delete_permission(request) is False

    course.tracked = True
    course.save(update_fields=["tracked"])
    admin_instance = ConnectorAdmin(Connector, AdminSite())
    request.user = User.objects.create_user(email="ops@example.edu")
    request.session = {}
    request._messages = FallbackStorage(request)
    admin_instance.sync_now(request, Connector.objects.filter(pk=connector.pk))

    assert SyncJob.objects.filter(
        connector=connector, course=course, reason=SyncJob.Reason.MANUAL, status="queued"
    ).exists()
