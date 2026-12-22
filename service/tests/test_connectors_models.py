"""Tests for connectors app models, constraints, admin protections, and secret masking."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.forms import ModelForm, model_to_dict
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
from engage.connectors.services import save_connector
from engage.http_guard import egress_policy_for
from engage.identity.models import LoginProvider
from engage.secret_store import generate_key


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
    assert any(
        "external_account_id" in fieldset[1].get("fields", ())
        for fieldset in connector_admin.fieldsets or ()
    )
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
def test_canvas_connector_validates_account_id_and_lms_provider_kind() -> None:
    """Canvas config accepts bounded path IDs and LMS-native login providers only."""
    canvas_provider = LoginProvider.objects.create(
        kind="canvas",
        name="Canvas",
        base_url="https://canvas.example.edu",
        client_id="canvas-client",
        client_secret_env="CANVAS_LOGIN_SECRET",
    )
    connector = Connector(
        kind=Connector.Kind.CANVAS,
        name="Canvas",
        login_provider=canvas_provider,
        base_url="https://canvas.example.edu",
        client_secret_env="CANVAS_API_TOKEN",
        external_account_id="  account:42_1  ",
    )
    connector.full_clean()
    assert connector.external_account_id == "account:42_1"

    connector.external_account_id = "../users"
    with pytest.raises(ValidationError) as exc_info:
        connector.full_clean()
    assert "external_account_id" in exc_info.value.message_dict

    institutional_provider = LoginProvider.objects.create(
        kind="oidc",
        name="Campus SSO",
        base_url="https://id.example.edu",
        issuer="https://id.example.edu",
        client_id="campus-client",
        client_secret_env="OIDC_LOGIN_SECRET",
    )
    connector.external_account_id = ""
    connector.login_provider = institutional_provider
    with pytest.raises(ValidationError) as exc_info:
        connector.full_clean()
    assert "login_provider" in exc_info.value.message_dict

    openedx_provider = LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://openedx.example.edu",
        client_id="openedx-client",
        client_secret_env="OPENEDX_LOGIN_SECRET",
    )
    connector.login_provider = openedx_provider
    connector.external_account_id = ""
    connector.full_clean()

    connector.kind = Connector.Kind.OPENEDX
    connector.external_account_id = "42"
    with pytest.raises(ValidationError) as exc_info:
        connector.full_clean()
    assert "external_account_id" in exc_info.value.message_dict


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [Connector.Kind.MOODLE, Connector.Kind.CANVAS])
def test_token_connectors_require_https_outside_debug(kind: str) -> None:
    """Moodle and Canvas cannot send their service tokens over plain HTTP in production."""
    from django.test import override_settings

    provider = LoginProvider.objects.create(
        kind=kind,
        name=kind,
        base_url="https://lms.example.edu",
        client_id="lms-client",
        client_secret_env="LMS_LOGIN_SECRET",
    )
    connector = Connector(
        kind=kind,
        name=kind,
        login_provider=provider,
        base_url="http://lms.example.edu",
        client_secret_env="LMS_API_TOKEN",
    )
    with override_settings(DEBUG=False):
        with pytest.raises(ValidationError) as exc_info:
            connector.full_clean()
    assert "base_url" in exc_info.value.message_dict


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


@pytest.mark.django_db
def test_lti_nrps_connector_validation_constraints_and_external_user_length() -> None:
    """LTI_NRPS validation: defaults blank base_url, allows shared base_url, rejects provider."""
    from engage.lti.models import LTIRegistration

    reg1 = LTIRegistration.objects.create(
        issuer="https://canvas.example.edu",
        client_id="client-1",
        auth_login_url="https://canvas.example.edu/auth",
        auth_token_url="https://canvas.example.edu/token",
        platform_jwks_url="https://canvas.example.edu/jwks",
    )
    reg2 = LTIRegistration.objects.create(
        issuer="https://canvas.example.edu",
        client_id="client-2",
        auth_login_url="https://canvas.example.edu/auth",
        auth_token_url="https://canvas.example.edu/token",
        platform_jwks_url="https://canvas.example.edu/jwks",
    )

    # Defaults blank base_url from issuer and needs no secret
    c1 = Connector(kind=Connector.Kind.LTI_NRPS, name="NRPS 1", registration=reg1)
    c1.full_clean()
    assert c1.base_url == "https://canvas.example.edu"
    c1.save()

    # Multiple LTI_NRPS connectors on the same base_url (different registrations) are allowed
    c2 = Connector(kind=Connector.Kind.LTI_NRPS, name="NRPS 2", registration=reg2)
    c2.full_clean()
    c2.save()

    # Duplicate (LTI_NRPS, registration) rejected
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Connector.objects.create(
                kind=Connector.Kind.LTI_NRPS,
                name="NRPS 1 dup",
                registration=reg1,
                base_url="https://canvas.example.edu",
            )

    # Missing registration rejected by clean() and DB CheckConstraint
    no_reg = Connector(kind=Connector.Kind.LTI_NRPS, name="Missing reg")
    with pytest.raises(ValidationError) as exc_info:
        no_reg.full_clean()
    assert "registration" in exc_info.value.message_dict
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Connector.objects.create(kind=Connector.Kind.LTI_NRPS, name="DB no reg")

    # login_provider rejected on LTI_NRPS
    lp = LoginProvider.objects.create(
        kind="openedx",
        name="LP",
        base_url="https://canvas.example.edu",
        client_id="lp-id",
        client_secret_env="LP_SECRET",
    )
    with_lp = Connector(
        kind=Connector.Kind.LTI_NRPS, name="With LP", registration=reg1, login_provider=lp
    )
    with pytest.raises(ValidationError) as lp_exc:
        with_lp.full_clean()
    assert "login_provider" in lp_exc.value.message_dict
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            Connector.objects.create(
                kind=Connector.Kind.LTI_NRPS,
                name="DB with LP",
                registration=reg2,
                login_provider=lp,
                base_url="https://canvas.example.edu",
            )

    # Non-NRPS requires non-blank base_url
    no_url = Connector(
        kind=Connector.Kind.OPENEDX,
        name="Missing URL",
        login_provider=lp,
        client_id="c",
        client_secret_env="X_SECRET",
    )
    with pytest.raises(ValidationError) as url_exc:
        no_url.full_clean()
    assert "base_url" in url_exc.value.message_dict

    # ExternalUser.external_user_id accepts 512 chars
    long_id = "u" * 512
    ext = ExternalUser.objects.create(connector=c1, external_user_id=long_id)
    ext.refresh_from_db()
    assert ext.external_user_id == long_id


@pytest.mark.django_db
def test_engage_doctor_lti_nrps_health_and_missing_tool_key(
    settings: Any,
) -> None:
    """engage_doctor skips secret check for LTI_NRPS and verifies ToolKey/auth_token_url."""
    import io

    from django.core.management import CommandError, call_command

    from engage.lti.models import LTIRegistration, ToolKey
    from engage.lti.tool_keys import rotate_tool_key

    settings.DEBUG = True
    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu"
    reg = LTIRegistration.objects.create(
        issuer="https://nrps-doc.example.edu",
        client_id="doc-client",
        auth_login_url="https://nrps-doc.example.edu/auth",
        auth_token_url="https://nrps-doc.example.edu/token",
        platform_jwks_url="https://nrps-doc.example.edu/jwks",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="Doc NRPS",
        registration=reg,
        base_url="https://nrps-doc.example.edu",
        enabled=True,
    )

    rotate_tool_key()
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert (
        "[OK]   Connector 'Doc NRPS': LTI Advantage signing key and token URL configured." in output
    )
    assert "missing or empty environment secret" not in output

    settings.ENGAGE_SECRETS_KEYS = (generate_key(),)
    out_unreadable = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_unreadable)
    unreadable = out_unreadable.getvalue()
    assert f"[FAIL] Connector 'Doc NRPS' ({connector.pk}): LTI tool key" in unreadable
    assert "LTI Advantage signing key and token URL configured" not in unreadable

    ToolKey.objects.all().delete()
    out_fail = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_fail)
    assert "no active LTI tool signing key is configured" in out_fail.getvalue()


def _admin_form(connector: Connector, internal_base_url: str) -> ModelForm[Connector]:
    """Submit the connector's admin form with another internal URL."""
    request = RequestFactory().get("/")
    request.user = User(is_active=True, is_staff=True, is_superuser=True)
    form_class = admin.site._registry[Connector].get_form(request, connector)
    data = {key: value for key, value in model_to_dict(connector).items() if value is not None}
    return form_class({**data, "internal_base_url": internal_base_url}, instance=connector)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "http://lms:8000",
        "http://LMS:8000/",
        "http://lms",
        "http://my_lms:8000/base",
        "http://localhost:8000",
        "http://10.0.0.5",
        "http://[fd12::5]:8000",
        "https://lms.internal",
        "",
    ],
)
def test_admin_form_accepts_every_internal_url_the_guard_accepts(
    connector: Connector, url: str
) -> None:
    """A container name has no dot, and the error messages tell operators to enter one here."""
    form = _admin_form(connector, url)
    assert form.is_valid(), form.errors
    save_connector(form.save(commit=False))
    connector.refresh_from_db()
    assert connector.internal_base_url == url.rstrip("/")
    if url:
        policy = egress_policy_for(f"{url.rstrip('/')}/x", internal_base_url=url)
        assert policy.allow_private


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@lms:8000",
        "http://lms.:8000",
        "http://lms:8000/?a=b",
        "http://lms:8000/#a",
        "http://lms:0",
        "http://lms:99999",
        "http://l ms:8000",
        "ftp://lms:8000",
        "lms:8000",
        "http://",
        "http://lms/" + "a" * 500,
    ],
)
def test_admin_form_refuses_an_internal_url_the_guard_refuses(
    connector: Connector, url: str
) -> None:
    """A URL that no request could use is refused in the form, not by a failed sync."""
    form = _admin_form(connector, url)
    assert list(form.errors) == ["internal_base_url"]
    connector.internal_base_url = url
    with pytest.raises(ValidationError):
        save_connector(connector)
