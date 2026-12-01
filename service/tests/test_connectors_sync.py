"""Tests for connectors sync services, job queuing, launch tracking, and worker command."""

from __future__ import annotations

import datetime
import io
import json
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
import requests
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import Capability, get_adapter
from engage.connectors.adapters.base import (
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
)
from engage.connectors.adapters.openedx import OPENEDX_ALLOWLIST, OpenEdxConnectorAdapter
from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SyncJob,
)
from engage.connectors.services import (
    CATALOGUE_RERUN_WINDOW,
    NUDGE_DELAY,
    claim_next_job,
    discover_courses,
    link_external_users_for,
    note_launch,
    reconcile_spaces,
    request_nudge_sync,
    sync_course,
    track_course,
)
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import resolve_provider_user
from engage.lti.models import LTIContext, LTIDeployment, LTIRegistration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import ensure_space


class FakeConnectorAdapter:
    """Configurable mock adapter for sync testing."""

    def __init__(
        self,
        course: RemoteCourse | None = None,
        enrollments: list[RemoteEnrollment] | None = None,
        groups: list[RemoteGroup] | None = None,
        resolved_users: dict[str, str] | None = None,
        check_findings: list[str] | None = None,
        fail_with_http_error: str | None = None,
        assert_outside_atomic: bool = False,
    ) -> None:
        self._course = course
        self._enrollments = enrollments if enrollments is not None else []
        self._groups = groups if groups is not None else []
        self._resolved_users = resolved_users if resolved_users is not None else {}
        self._check_findings = check_findings if check_findings is not None else []
        self._fail_with_http_error = fail_with_http_error
        self.assert_outside_atomic = assert_outside_atomic
        self.check_called = False

    def capabilities(self) -> frozenset[Capability]:
        return frozenset(
            {
                Capability.ENROLLMENTS,
                Capability.GROUPS,
                Capability.COURSE_STAFF,
                Capability.COURSE_CATALOGUE,
            }
        )

    def get_course(self, external_id: str) -> RemoteCourse | None:
        if self.assert_outside_atomic:
            assert not connection.in_atomic_block, "HTTP get_course must not run in atomic block"
        if self._fail_with_http_error:
            raise ConnectorHttpError(self._fail_with_http_error)
        return self._course

    def iter_courses(self) -> Any:
        if self.assert_outside_atomic:
            assert not connection.in_atomic_block, "HTTP iter_courses must not run in atomic block"
        if self._fail_with_http_error:
            raise ConnectorHttpError(self._fail_with_http_error)
        if self._course:
            yield self._course

    def iter_enrollments(self, course_external_id: str) -> Any:
        if self.assert_outside_atomic:
            assert not connection.in_atomic_block, "HTTP iter_enrollments in atomic block"
        if self._fail_with_http_error:
            raise ConnectorHttpError(self._fail_with_http_error)
        yield from self._enrollments

    def iter_groups(self, course_external_id: str) -> Any:
        if self.assert_outside_atomic:
            assert not connection.in_atomic_block, "HTTP iter_groups in atomic block"
        if self._fail_with_http_error:
            raise ConnectorHttpError(self._fail_with_http_error)
        yield from self._groups

    def resolve_user_ids(self, usernames: Any) -> dict[str, str]:
        if self.assert_outside_atomic:
            assert not connection.in_atomic_block, "HTTP resolve_user_ids in atomic block"
        if self._fail_with_http_error:
            raise ConnectorHttpError(self._fail_with_http_error)
        return {u: self._resolved_users[u] for u in usernames if u in self._resolved_users}

    def check(self) -> list[str]:
        self.check_called = True
        return self._check_findings


@pytest.fixture
def test_login_provider(db: Any, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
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
def connector(test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Fixture providing an enabled Connector with valid client secret."""
    monkeypatch.setenv("ENGAGE_CONNECTOR_SECRET", "super-secret-token")
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test Open edX",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="connector-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
        sync_interval=datetime.timedelta(hours=6),
        auto_track_launched_courses=True,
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


@pytest.mark.django_db
def test_track_course(connector: Connector) -> None:
    """Verify track_course creates or updates Course and enqueues SyncJob."""
    staff_user = User.objects.create_user(email="staff@example.edu", display_name="Staff Member")

    # 1. Staff actor -> reason="manual"
    c1 = track_course(
        connector,
        "course-v1:EdX+DemoX+Demo",
        actor=staff_user,
        title="Demo Course",
        short_code="DemoX",
    )
    assert c1.tracked is True
    assert c1.title == "Demo Course"
    assert c1.short_code == "DemoX"

    job1 = SyncJob.objects.filter(course=c1).first()
    assert job1 is not None
    assert job1.reason == SyncJob.Reason.MANUAL
    assert job1.status == SyncJob.Status.QUEUED

    # 2. Automated actor=None -> reason="schedule"
    c2 = track_course(
        connector,
        "course-v1:EdX+Auto+Track",
        actor=None,
    )
    assert c2.tracked is True
    job2 = SyncJob.objects.filter(course=c2).first()
    assert job2 is not None
    assert job2.reason == SyncJob.Reason.SCHEDULE


@pytest.mark.django_db
def test_sync_course_full_lifecycle(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full sync lifecycle: add, role update, group sync, deactivation, and reactivation."""
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title="Computer Science 101",
        short_code="CS101",
        starts_at=timezone.now(),
        ends_at=None,
    )
    enrollments_v1 = [
        RemoteEnrollment(
            member=RemoteMember(username="alice", external_user_id="101"),
            role="learner",
            is_active=True,
        ),
        RemoteEnrollment(
            member=RemoteMember(username="bob", external_user_id="102"),
            role="teaching_staff",
            is_active=True,
        ),
        RemoteEnrollment(
            member=RemoteMember(username="charlie", external_user_id="103"),
            role="learner",
            is_active=True,
        ),
    ]
    groups_v1 = [
        RemoteGroup(
            kind="cohort",
            external_id="cohort-1",
            name="Cohort Alpha",
            members=(RemoteMember(username="alice", external_user_id="101"),),
        )
    ]

    adapter = FakeConnectorAdapter(course=remote_c, enrollments=enrollments_v1, groups=groups_v1)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job1 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    res1 = sync_course(job1)
    assert res1.status == "succeeded"
    assert res1.counters["enrollments_added"] == 3
    assert res1.counters["groups_synced"] == 1
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 3
    assert CourseGroup.objects.filter(course=course).count() == 1
    assert CourseGroupMembership.objects.filter(group__course=course).count() == 1

    # Check teaching staff role
    bob_enroll = Enrollment.objects.get(course=course, external_user__external_user_id="102")
    assert bob_enroll.role == "teaching_staff"

    # Step 2: Role change (alice becomes teaching_staff), Charlie deactivated, Dave added
    enrollments_v2 = [
        RemoteEnrollment(
            member=RemoteMember(username="alice", external_user_id="101"),
            role="teaching_staff",
            is_active=True,
        ),
        RemoteEnrollment(
            member=RemoteMember(username="bob", external_user_id="102"),
            role="teaching_staff",
            is_active=True,
        ),
        RemoteEnrollment(
            member=RemoteMember(username="dave", external_user_id="104"),
            role="learner",
            is_active=True,
        ),
    ]
    groups_v2 = [
        RemoteGroup(
            kind="team",
            external_id="team-1",
            name="Team Blue",
            members=(RemoteMember(username="dave", external_user_id="104"),),
        )
    ]
    adapter._enrollments = enrollments_v2
    adapter._groups = groups_v2

    job2 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res2 = sync_course(job2)
    assert res2.status == "succeeded"
    assert res2.counters["enrollments_added"] == 1
    assert res2.counters["enrollments_updated"] == 1  # Alice changed role
    assert res2.counters["enrollments_deactivated"] == 1  # Charlie deactivated

    # Charlie is now inactive
    charlie_enroll = Enrollment.objects.get(course=course, external_user__external_user_id="103")
    assert charlie_enroll.is_active is False
    assert charlie_enroll.ended_at is not None

    # Alice is now teaching_staff
    alice_enroll = Enrollment.objects.get(course=course, external_user__external_user_id="101")
    assert alice_enroll.role == "teaching_staff"

    # Groups changed: cohort-1 deleted, team-1 added
    assert not CourseGroup.objects.filter(course=course, external_id="cohort-1").exists()
    assert CourseGroup.objects.filter(course=course, external_id="team-1").exists()

    # Step 3: Reactivation (Charlie returns active)
    enrollments_v3 = [
        *enrollments_v2,
        RemoteEnrollment(
            member=RemoteMember(username="charlie", external_user_id="103"),
            role="learner",
            is_active=True,
        ),
    ]
    adapter._enrollments = enrollments_v3
    job3 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res3 = sync_course(job3)
    assert res3.status == "succeeded"
    assert res3.counters["enrollments_reactivated"] == 1
    charlie_enroll.refresh_from_db()
    assert charlie_enroll.is_active is True
    assert charlie_enroll.ended_at is None


@pytest.mark.django_db
def test_shrink_guard(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify shrink guard blocks suspicious shrinkage unless allow_shrink is True."""
    # Seed 25 active enrollments
    for i in range(25):
        ext_user = ExternalUser.objects.create(
            connector=connector,
            external_user_id=f"user-{i}",
            username=f"user{i}",
        )
        Enrollment.objects.create(
            course=course,
            external_user=ext_user,
            role="learner",
            is_active=True,
        )

    assert Enrollment.objects.filter(course=course, is_active=True).count() == 25

    # Snapshot returns only 10 enrollments (< 50% of 25)
    shrink_enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username=f"user{i}", external_user_id=f"user-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(10)
    ]
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=shrink_enrollments)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    # 1. Normal sync fails with suspicious_shrink, zero changes written
    res = sync_course(job, allow_shrink=False)
    assert res.status == "failed"
    assert res.error_code == "suspicious_shrink"
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 25

    job.refresh_from_db()
    assert job.status == SyncJob.Status.FAILED
    assert job.error_code == "suspicious_shrink"

    # 2. allow_shrink=True bypasses guard and applies shrinkage
    job2 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res2 = sync_course(job2, allow_shrink=True)
    assert res2.status == "succeeded"
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 10
    assert Enrollment.objects.filter(course=course, is_active=False).count() == 15


@pytest.mark.django_db
def test_too_large_ceiling(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify roster size exceeding ENGAGE_SYNC_MAX_ENROLLMENTS aborts with too_large."""
    monkeypatch.setattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 5, raising=False)

    raw_enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username=f"user{i}", external_user_id=f"u-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(10)
    ]
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=raw_enrollments)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    res = sync_course(job)
    assert res.status == "failed"
    assert res.error_code == "too_large"
    assert ExternalUser.objects.count() == 0


@pytest.mark.django_db
def test_course_missing_upstream(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify course missing upstream marks course missing and later archived along with spaces."""
    adapter = FakeConnectorAdapter(course=None)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    # Initialize space for course and a group space
    ensure_space(course)
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.SECTION,
        external_id="sec-missing",
        name="Section Missing",
    )
    ensure_space(group)
    assert course.space.status == Organization.Status.ACTIVE
    assert group.space.status == Organization.Status.ACTIVE

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    res = sync_course(job)
    assert res.status == "succeeded"
    course.refresh_from_db()
    assert course.status == Course.Status.MISSING
    assert course.missing_since is not None

    # Spaces remain active while merely missing (< 7 days)
    course.space.refresh_from_db()
    group.space.refresh_from_db()
    assert course.space.status == Organization.Status.ACTIVE
    assert group.space.status == Organization.Status.ACTIVE

    # Simulate 8 days later
    course.missing_since = timezone.now() - datetime.timedelta(days=8)
    course.save()

    job2 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res2 = sync_course(job2)
    assert res2.status == "succeeded"
    course.refresh_from_db()
    assert course.status == Course.Status.ARCHIVED

    # Spaces must be transitioned to ARCHIVED status
    course.space.refresh_from_db()
    group.space.refresh_from_db()
    assert course.space.status == Organization.Status.ARCHIVED
    assert group.space.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_sync_idempotency(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a second sync of identical snapshot does zero changes."""
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username=f"user{i}", external_user_id=f"u-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(5)
    ]
    groups = [
        RemoteGroup(
            kind="cohort",
            external_id="cohort-1",
            name="Cohort A",
            members=(RemoteMember(username="user0", external_user_id="u-0"),),
        )
    ]
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=enrollments, groups=groups)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    # First sync
    job1 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res1 = sync_course(job1)
    assert res1.status == "succeeded"
    assert res1.counters["enrollments_added"] == 5

    # Second sync with identical data
    job2 = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res2 = sync_course(job2)
    assert res2.status == "succeeded"
    assert res2.counters["enrollments_added"] == 0
    assert res2.counters["enrollments_updated"] == 0
    assert res2.counters["enrollments_deactivated"] == 0
    assert res2.counters["enrollments_reactivated"] == 0


@pytest.mark.django_db
def test_constant_query_count(
    connector: Connector,
    django_assert_num_queries: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify sync query count is constant regardless of roster size."""
    remote_c1 = RemoteCourse(
        external_id="course-1",
        title="Course 1",
        short_code="C1",
        starts_at=None,
        ends_at=None,
    )
    c1 = Course.objects.create(connector=connector, external_id="course-1", tracked=True)
    c2 = Course.objects.create(connector=connector, external_id="course-2", tracked=True)

    # Course 1: 5 enrollments
    enrollments_small = [
        RemoteEnrollment(
            member=RemoteMember(username=f"small_u{i}", external_user_id=f"sm-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(5)
    ]
    # Course 2: 100 enrollments
    enrollments_large = [
        RemoteEnrollment(
            member=RemoteMember(username=f"large_u{i}", external_user_id=f"lg-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(100)
    ]

    adapter = FakeConnectorAdapter(course=remote_c1, enrollments=enrollments_small)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job1 = SyncJob.objects.create(
        connector=connector,
        course=c1,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    with CaptureQueriesContext(connection) as captured_small:
        sync_course(job1)
    queries_small = len(captured_small)

    remote_c2 = RemoteCourse(
        external_id="course-2",
        title="Course 2",
        short_code="C2",
        starts_at=None,
        ends_at=None,
    )
    adapter._course = remote_c2
    adapter._enrollments = enrollments_large

    job2 = SyncJob.objects.create(
        connector=connector,
        course=c2,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )

    with CaptureQueriesContext(connection) as captured_large:
        sync_course(job2)
    queries_large = len(captured_large)

    assert queries_small == queries_large, (
        f"Query count mismatch: small={queries_small}, large={queries_large}"
    )


@pytest.mark.django_db
def test_linking_at_sync_and_login(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ExternalUser links to User both during sync and at OAuth login."""
    # 1. Existing user with ProviderAccount exists BEFORE sync
    user1 = User.objects.create_user(email="alice@example.edu", display_name="Alice A")
    ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="user-alice",
        user=user1,
        username="alice",
    )

    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username="alice", external_user_id="user-alice"),
            role="learner",
            is_active=True,
        ),
        RemoteEnrollment(
            member=RemoteMember(username="bob", external_user_id="user-bob"),
            role="learner",
            is_active=True,
        ),
    ]
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=enrollments)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    sync_course(job)

    # Alice should be linked to user1; Bob is unlinked (user=None)
    ext_alice = ExternalUser.objects.get(connector=connector, external_user_id="user-alice")
    ext_bob = ExternalUser.objects.get(connector=connector, external_user_id="user-bob")
    assert ext_alice.user == user1
    assert ext_bob.user is None

    # 2. Bob logs in via OAuth for the first time -> resolve_provider_user
    bob_profile = Profile(
        external_user_id="user-bob",
        username="bob",
        email="bob@example.edu",
        name="Bob Builder",
    )
    bob_user = resolve_provider_user(connector.login_provider, bob_profile)

    # ExternalUser for Bob is now linked!
    ext_bob.refresh_from_db()
    assert ext_bob.user == bob_user


@pytest.mark.django_db
def test_claim_next_job_and_crash_recovery(connector: Connector, course: Course) -> None:
    """Verify job claiming, retry backoff, and 30-minute crash recovery."""
    now = timezone.now()

    # 1. Hung job recovery
    hung_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        not_before=now - datetime.timedelta(minutes=40),
        claimed_at=now - datetime.timedelta(minutes=35),
    )

    claim_next_job("worker-test", now=now)
    hung_job.refresh_from_db()
    assert hung_job.status == SyncJob.Status.QUEUED
    assert hung_job.attempts == 1
    assert hung_job.claimed_at is None
    assert hung_job.not_before == now + datetime.timedelta(minutes=2)

    # Claiming at backoff time succeeds
    claimed = claim_next_job("worker-test", now=now + datetime.timedelta(minutes=2))
    assert claimed is not None
    assert claimed.id == hung_job.id
    assert claimed.status == SyncJob.Status.RUNNING
    assert claimed.attempts == 1
    assert claimed.claimed_at == now + datetime.timedelta(minutes=2)

    # 2. Transient failure retry backoff
    claimed.attempts = 1
    from engage.connectors.services import _handle_job_failure

    _handle_job_failure(claimed, "upstream_error", now=now)
    claimed.refresh_from_db()
    assert claimed.status == SyncJob.Status.QUEUED
    assert claimed.attempts == 2
    # delay for attempt 2 is 2^2 = 4 minutes
    assert claimed.not_before == now + datetime.timedelta(minutes=4)

    # 3. Permanent failure after 5 attempts. The failed job was requeued, so this worker
    # must claim it again before failing it again.
    reclaimed = claim_next_job("worker-test", now=now + datetime.timedelta(minutes=10))
    assert reclaimed is not None
    claimed = reclaimed
    claimed.attempts = 4
    _handle_job_failure(claimed, "upstream_error", now=now)
    claimed.refresh_from_db()
    assert claimed.status == SyncJob.Status.FAILED
    assert claimed.attempts == 5
    assert claimed.finished_at is not None


@pytest.mark.django_db
def test_note_launch_efficiency(
    connector: Connector,
    django_assert_num_queries: Any,
) -> None:
    """Verify note_launch executes in <= 3 queries with no HTTP."""
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-client-id",
        auth_login_url="https://canvas.instructure.com/api/lti/authorize",
        auth_token_url="https://canvas.instructure.com/api/lti/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/jwks",
    )
    connector.registration = reg
    connector.save()

    deployment = LTIDeployment.objects.create(
        registration=reg,
        deployment_id="dep-123",
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="course-canvas-999",
        title="Canvas Course 999",
        label="CC999",
    )

    # First launch: creates course, enqueues launch job
    with CaptureQueriesContext(connection) as ctx_create:
        note_launch(context)
    # connector, course lookup, savepoint pair, insert, job: the savepoint is counted
    assert len(ctx_create) <= 6

    created_course = Course.objects.get(connector=connector, external_id="course-canvas-999")
    assert created_course.tracked is True
    assert created_course.lti_context == context

    job = SyncJob.objects.filter(course=created_course, reason=SyncJob.Reason.LAUNCH).first()
    assert job is not None
    assert job.status == SyncJob.Status.QUEUED

    # Subsequent launch when sync is due: exactly 3 queries (connector, course, job)
    job.delete()
    created_course.synced_at = timezone.now() - datetime.timedelta(minutes=20)
    created_course.save()

    with CaptureQueriesContext(connection) as ctx_due:
        note_launch(context)
    assert len(ctx_due) <= 3

    # Launch within 15 min: course already synced recently -> <= 2 queries (connector, course)
    created_course.synced_at = timezone.now()
    created_course.save()
    SyncJob.objects.filter(course=created_course).delete()

    with CaptureQueriesContext(connection) as ctx_not_due:
        note_launch(context)
    assert len(ctx_not_due) <= 2
    assert not SyncJob.objects.filter(course=created_course).exists()


@pytest.mark.django_db
def test_engage_sync_commands(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify engage_sync --once, --course, and --discover management command options."""
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=[])
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    # 1. engage_sync --course
    call_command("engage_sync", "--course", str(course.id))
    course.refresh_from_db()
    assert course.synced_at is not None

    # 2. engage_sync --connector --discover
    remote_c2 = RemoteCourse(
        external_id="course-discovered-1",
        title="Discovered Course 1",
        short_code="DC1",
        starts_at=None,
        ends_at=None,
    )
    adapter._course = remote_c2
    call_command("engage_sync", "--connector", str(connector.id), "--discover")
    assert Course.objects.filter(connector=connector, external_id="course-discovered-1").exists()

    # 3. engage_sync --once
    # Set course.synced_at to 10 hours ago so enqueue_due queues it
    course.synced_at = timezone.now() - datetime.timedelta(hours=10)
    course.save()

    call_command("engage_sync", "--once")
    course.refresh_from_db()
    # It should have run and finished
    job = SyncJob.objects.filter(course=course, reason=SyncJob.Reason.SCHEDULE).first()
    assert job is not None
    assert job.status == SyncJob.Status.SUCCEEDED


@pytest.mark.django_db
def test_purge_expired_sync_jobs(connector: Connector, course: Course) -> None:
    """Verify engage_purge_expired purges finished SyncJobs older than 30 days."""
    now = timezone.now()

    # Old finished job (35 days old)
    old_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        finished_at=now - datetime.timedelta(days=35),
    )
    # Recent finished job (5 days old)
    recent_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        finished_at=now - datetime.timedelta(days=5),
    )

    call_command("engage_purge_expired")
    assert not SyncJob.objects.filter(id=old_job.id).exists()
    assert SyncJob.objects.filter(id=recent_job.id).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_connector_checks(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify engage_doctor checks connector secret env var and warns on stalled worker queue."""
    # Stalled queue: job created 15 hours ago (> 2 * sync_interval which is 12h)
    old_queued_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        created_at=timezone.now() - datetime.timedelta(hours=15),
    )
    # Manually update created_at because auto_now_add overrides on creation
    SyncJob.objects.filter(id=old_queued_job.id).update(
        created_at=timezone.now() - datetime.timedelta(hours=15)
    )

    # Run doctor with --skip-network
    call_command("engage_doctor", "--skip-network")

    # If connector secret env is missing, doctor fails with CommandError
    monkeypatch.delenv(connector.client_secret_env, raising=False)
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", "--skip-network")
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)


@pytest.mark.django_db(transaction=True)
def test_no_http_inside_atomic(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify adapter fetch methods are never called inside a database transaction."""
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username="student1", external_user_id="s1"),
            role="learner",
            is_active=True,
        )
    ]
    adapter = FakeConnectorAdapter(
        course=remote_c, enrollments=enrollments, assert_outside_atomic=True
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res = sync_course(job)
    assert res.status == "succeeded"


@pytest.mark.django_db
def test_claim_next_job_hung_recovery_with_duplicate_queued(
    connector: Connector, course: Course
) -> None:
    """Verify hung job recovery skips hung job if duplicate queued job exists without error."""
    now = timezone.now()
    hung_time = now - datetime.timedelta(minutes=45)

    hung_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=hung_time,
        attempts=1,
    )
    queued_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    claimed = claim_next_job("worker-test", now=now)
    assert claimed is not None
    assert claimed.id == queued_job.id

    hung_job.refresh_from_db()
    assert hung_job.status == SyncJob.Status.SKIPPED
    assert hung_job.error_code == "superseded_while_hung"
    assert hung_job.attempts == 2
    assert hung_job.finished_at is not None


@pytest.mark.django_db
def test_claim_next_job_hung_recovery_max_attempts(connector: Connector, course: Course) -> None:
    """Verify hung job fails with hung_timeout when attempts reach 5."""
    now = timezone.now()
    hung_time = now - datetime.timedelta(minutes=45)

    hung_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=hung_time,
        attempts=4,
    )

    claimed = claim_next_job("worker-test", now=now)
    assert claimed is None

    hung_job.refresh_from_db()
    assert hung_job.status == SyncJob.Status.FAILED
    assert hung_job.error_code == "hung_timeout"
    assert hung_job.attempts == 5


@pytest.mark.django_db
def test_claim_next_job_hung_recovery_requeues(connector: Connector, course: Course) -> None:
    """Verify hung job transitions to queued with backoff when no duplicate exists."""
    now = timezone.now()
    hung_time = now - datetime.timedelta(minutes=45)

    hung_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=hung_time,
        attempts=0,
    )

    claimed = claim_next_job("worker-test", now=now)
    assert claimed is None

    hung_job.refresh_from_db()
    assert hung_job.status == SyncJob.Status.QUEUED
    assert hung_job.claimed_at is None
    assert hung_job.attempts == 1
    assert hung_job.not_before == now + datetime.timedelta(minutes=2)


@pytest.mark.django_db
def test_handle_job_failure_collision_with_duplicate_queued(
    connector: Connector, course: Course
) -> None:
    """Verify retryable failure is skipped instead of crashing when duplicate queued job exists.

    The skipped job keeps the real failure code, so the cause is not hidden by the supersede.
    """
    from engage.connectors.services import _handle_job_failure

    now = timezone.now()

    running_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
        attempts=1,
    )
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    result = _handle_job_failure(running_job, "upstream_error", now=now)
    assert result.status == "skipped"
    assert result.error_code == "upstream_error"

    running_job.refresh_from_db()
    assert running_job.status == SyncJob.Status.SKIPPED
    assert running_job.error_code == "upstream_error"
    assert running_job.finished_at == now


def _commit_queued_job_from_another_connection(
    connector: Connector, course: Course, not_before: datetime.datetime
) -> None:
    """Insert a queued job for the course from a second thread, so it commits on its own connection.

    A real concurrent enqueue is a separate transaction. Inserting it on this connection would
    put it inside the savepoint the code under test rolls back, and the race would vanish.

    Args:
        connector: Connector of the course.
        course: Course whose queue slot is taken.
        not_before: Earliest run time for the queued job.
    """
    errors: list[BaseException] = []

    def insert() -> None:
        try:
            SyncJob.objects.create(
                connector=connector,
                course=course,
                reason=SyncJob.Reason.MANUAL,
                status=SyncJob.Status.QUEUED,
                not_before=not_before,
            )
        except BaseException as exc:  # re-raised below, on the test thread
            errors.append(exc)
        finally:
            connection.close()

    worker = threading.Thread(target=insert)
    worker.start()
    worker.join()
    assert not errors, errors


@pytest.mark.django_db
def test_superseded_job_keeps_its_error_and_says_why(connector: Connector, course: Course) -> None:
    """A superseded job keeps its real error code and detail, and notes why it was skipped."""
    from engage.connectors.services import _supersede

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
        error_code="auth_failed",
        error_detail="HTTP 401 from the course endpoint",
    )
    now = timezone.now()

    _supersede(job, now)

    assert job.status == SyncJob.Status.SKIPPED
    assert job.finished_at == now
    assert job.error_code == "auth_failed"
    assert job.error_detail == "Superseded by a newer queued job. HTTP 401 from the course endpoint"


@pytest.mark.django_db(transaction=True)
def test_failure_requeue_that_loses_a_race_to_a_queued_insert_is_superseded(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A queued job committed after the sibling check must not crash the requeue or stay RUNNING."""
    from engage.connectors.services import _handle_job_failure

    if not connection.features.supports_nulls_distinct_unique_constraints:
        pytest.skip("requires PostgreSQL >= 15: SQLite does not enforce queued dedupe here")
    now = timezone.now()
    running_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
        attempts=1,
    )
    real_save = running_job.save
    raced = False

    def save_after_concurrent_enqueue(*args: Any, **kwargs: Any) -> None:
        # A manual sync commits a queued job after the sibling check and before this requeue.
        nonlocal raced
        if not raced:
            raced = True
            _commit_queued_job_from_another_connection(connector, course, now)
        real_save(*args, **kwargs)

    monkeypatch.setattr(running_job, "save", save_after_concurrent_enqueue)

    result = _handle_job_failure(running_job, "upstream_error", now=now)

    assert raced
    assert result.status == "skipped"
    assert result.error_code == "upstream_error"
    running_job.refresh_from_db()
    assert running_job.status == SyncJob.Status.SKIPPED
    assert running_job.finished_at == now


@pytest.mark.django_db(transaction=True)
def test_hung_requeue_that_loses_a_race_to_a_queued_insert_is_superseded(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hung recovery must supersede a hung job whose requeue hits the queued-dedupe index."""
    if not connection.features.supports_nulls_distinct_unique_constraints:
        pytest.skip("requires PostgreSQL >= 15: SQLite does not enforce queued dedupe here")
    now = timezone.now()
    hung_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now - datetime.timedelta(minutes=45),
    )
    real_save = SyncJob.save
    raced = False

    def save_after_concurrent_enqueue(self: SyncJob, *args: Any, **kwargs: Any) -> None:
        # A manual sync commits a queued job after the sibling check and before the requeue.
        nonlocal raced
        if self.pk == hung_job.pk and self.status == SyncJob.Status.QUEUED and not raced:
            raced = True
            _commit_queued_job_from_another_connection(connector, course, now)
        real_save(self, *args, **kwargs)

    monkeypatch.setattr(SyncJob, "save", save_after_concurrent_enqueue)

    claimed = claim_next_job("worker-test", now=now)

    assert raced
    hung_job.refresh_from_db()
    assert hung_job.status == SyncJob.Status.SKIPPED
    assert hung_job.error_code == "superseded_while_hung"
    # The job committed by the concurrent insert is the one that gets claimed.
    assert claimed is not None
    assert claimed.id != hung_job.id


def _launch_course(connector: Connector) -> tuple[LTIContext, Course]:
    """Link a tracked course to an LTI context, synced a minute ago, inside the launch window."""
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="launch-client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-launch")
    ctx = LTIContext.objects.create(
        deployment=dep, context_id="course-launch", title="Launch Course", label="LCH"
    )
    course = Course.objects.create(
        connector=connector,
        external_id="course-launch",
        tracked=True,
        lti_context=ctx,
        synced_at=timezone.now() - datetime.timedelta(minutes=1),
    )
    return ctx, course


def _link_learner(
    connector: Connector,
    user: User,
    external_user_id: str,
    *,
    created_at: datetime.datetime | None = None,
) -> None:
    """Give a learner a login on the connector's login provider, as a successful sign-in does.

    Args:
        connector: Connector whose login provider the account is created on.
        user: Engage user the account belongs to.
        external_user_id: LMS user id the account carries.
        created_at: Link time to backdate to. The field is set on insert, so it is updated after.
    """
    account = ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id=external_user_id, user=user
    )
    if created_at is not None:
        ProviderAccount.objects.filter(pk=account.pk).update(created_at=created_at)


def _drain_launch_jobs(course: Course, at: datetime.datetime) -> None:
    """Finish the course's queued jobs as successful syncs at the given time, as a worker does.

    Args:
        course: Course whose queued jobs succeed.
        at: Finish time recorded on the jobs, which the course also takes as its sync time.
    """
    SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED).update(
        status=SyncJob.Status.SUCCEEDED, finished_at=at
    )
    Course.objects.filter(pk=course.pk).update(synced_at=at)


def _mirror_learner(
    connector: Connector, course: Course, email: str, *, is_active: bool = True
) -> User:
    """Mirror one linked learner into the course and reconcile its space, as a sync does."""
    user = User.objects.create_user(email=email, display_name="Mirrored Learner")
    _link_learner(connector, user, f"id-{email}")
    ext = ExternalUser.objects.create(
        connector=connector, external_user_id=f"id-{email}", username=email, user=user
    )
    Enrollment.objects.create(
        course=course, external_user=ext, role=Enrollment.Role.LEARNER, is_active=is_active
    )
    reconcile_spaces(course)
    return user


@pytest.mark.django_db
def test_launch_queues_a_sync_for_a_user_missing_from_a_fresh_mirror(
    connector: Connector,
) -> None:
    """A first launch queues a sync even when the course synced within 15 minutes.

    Without it, the learner sees no spaces until the next scheduled sync.
    """
    ctx, course = _launch_course(connector)
    learner = User.objects.create_user(email="first@example.edu", display_name="First")
    _link_learner(connector, learner, "first-id")

    note_launch(ctx, user=learner)

    job = SyncJob.objects.get(course=course, status=SyncJob.Status.QUEUED)
    assert job.reason == SyncJob.Reason.LAUNCH


@pytest.mark.django_db
def test_launch_by_a_mirrored_learner_leaves_a_fresh_course_alone(connector: Connector) -> None:
    """A learner who is already mirrored does not trigger a sync inside the window."""
    ctx, course = _launch_course(connector)
    learner = _mirror_learner(connector, course, "mirrored@example.edu")

    note_launch(ctx, user=learner)

    assert not SyncJob.objects.filter(course=course).exists()


@pytest.mark.django_db
def test_first_login_inside_the_debounce_queues_no_lms_sync(
    connector: Connector, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    """A first link into a course synced under five minutes ago queues no LMS sync.

    The enrolment is already mirrored, so the learner's memberships come from a local reconcile
    after commit. Queueing a full sync here would repeat for every first sign-in at term start.
    """
    _ctx, course = _launch_course(connector)
    ext = ExternalUser.objects.create(
        connector=connector, external_user_id="link-id-1", username="rostered"
    )
    Enrollment.objects.create(course=course, external_user=ext, role=Enrollment.Role.LEARNER)
    # The last sync created the space while the learner had no login, so no membership yet.
    reconcile_spaces(course)
    course.refresh_from_db()
    user = User.objects.create_user(email="rostered@example.edu", display_name="Rostered")
    account = ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="link-id-1",
        user=user,
        username="rostered",
    )

    with django_capture_on_commit_callbacks(execute=True):
        link_external_users_for(account)

    assert not SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).exists()
    assert Membership.objects.filter(
        organization_id=course.space_id, user=user, state=Membership.State.ACTIVE
    ).exists()


@pytest.mark.django_db
def test_first_login_queues_a_launch_sync_when_the_reconcile_fails(
    connector: Connector,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """A failed local reconcile after a first link falls back to a queued launch sync."""
    _ctx, course = _launch_course(connector)
    ext = ExternalUser.objects.create(
        connector=connector, external_user_id="link-id-3", username="fallback"
    )
    Enrollment.objects.create(course=course, external_user=ext, role=Enrollment.Role.LEARNER)
    user = User.objects.create_user(email="fallback@example.edu", display_name="Fallback")
    account = ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="link-id-3",
        user=user,
        username="fallback",
    )

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("reconcile failed")

    monkeypatch.setattr("engage.connectors.services.reconcile_spaces", fail)
    with django_capture_on_commit_callbacks(execute=True):
        link_external_users_for(account)

    queued = SyncJob.objects.get(course=course, status=SyncJob.Status.QUEUED)
    assert queued.reason == SyncJob.Reason.LAUNCH


@pytest.mark.django_db
def test_first_login_on_a_disabled_connector_waits_for_the_queued_sync(
    connector: Connector,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """A disabled connector grants no memberships from a link. Its launch sync waits unclaimed."""
    _ctx, course = _launch_course(connector)
    connector.enabled = False
    connector.save(update_fields=["enabled", "updated_at"])
    ext = ExternalUser.objects.create(
        connector=connector, external_user_id="link-id-4", username="paused"
    )
    Enrollment.objects.create(course=course, external_user=ext, role=Enrollment.Role.LEARNER)
    user = User.objects.create_user(email="paused@example.edu", display_name="Paused")
    account = ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="link-id-4",
        user=user,
        username="paused",
    )

    with django_capture_on_commit_callbacks(execute=True):
        link_external_users_for(account)

    assert not Membership.objects.filter(user=user).exists()
    queued = SyncJob.objects.get(course=course, status=SyncJob.Status.QUEUED)
    assert queued.reason == SyncJob.Reason.LAUNCH


@pytest.mark.django_db
def test_first_login_queues_a_launch_sync_when_the_course_never_synced(
    connector: Connector,
) -> None:
    """A course with no sync yet has no mirrored enrolments, so the first link queues a sync."""
    _ctx, course = _launch_course(connector)
    course.synced_at = None
    course.save(update_fields=["synced_at", "updated_at"])
    ext = ExternalUser.objects.create(
        connector=connector, external_user_id="link-id-2", username="newcomer"
    )
    Enrollment.objects.create(course=course, external_user=ext, role=Enrollment.Role.LEARNER)
    user = User.objects.create_user(email="newcomer@example.edu", display_name="Newcomer")
    account = ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="link-id-2",
        user=user,
        username="newcomer",
    )

    link_external_users_for(account)

    queued = SyncJob.objects.get(course=course, status=SyncJob.Status.QUEUED)
    assert queued.reason == SyncJob.Reason.LAUNCH


@pytest.mark.django_db
def test_first_login_inside_the_debounce_gets_space_memberships_after_the_queued_sync(
    connector: Connector,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """A first sign-in within five minutes of a sync still gets course and section memberships.

    The sync mirrors the enrolment before the learner has a login, so no membership exists yet.
    The first link inside the debounce queues no LMS sync. The local reconcile that runs after the
    link commits creates the memberships in the course and section spaces.
    """
    remote_c = RemoteCourse(
        external_id="course-v1:Campus+CS102+2026_T1",
        title="Intro to CS II",
        short_code="CS102",
        starts_at=timezone.now(),
        ends_at=None,
    )
    member = RemoteMember(username="dana", external_user_id="201")
    adapter = FakeConnectorAdapter(
        course=remote_c,
        enrollments=[RemoteEnrollment(member=member, role="learner", is_active=True)],
        groups=[RemoteGroup(kind="section", external_id="sec-a", name="A", members=(member,))],
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    course = Course.objects.create(
        connector=connector,
        external_id=remote_c.external_id,
        title=remote_c.title,
        short_code=remote_c.short_code,
        tracked=True,
    )
    first_sync = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    assert sync_course(first_sync).status == "succeeded"

    with django_capture_on_commit_callbacks(execute=True):
        user = resolve_provider_user(
            connector.login_provider,
            Profile(external_user_id="201", username="dana", email="dana@example.edu", name="Dana"),
        )

    assert claim_next_job("worker-test", now=timezone.now()) is None
    course.refresh_from_db()
    section = CourseGroup.objects.get(course=course, external_id="sec-a")
    assert Membership.objects.filter(
        organization_id=course.space_id, user=user, state=Membership.State.ACTIVE
    ).exists()
    assert Membership.objects.filter(
        organization_id=section.space_id, user=user, state=Membership.State.ACTIVE
    ).exists()


@pytest.mark.django_db
def test_launch_by_a_learner_who_left_the_space_does_not_requeue(connector: Connector) -> None:
    """A learner who left keeps a membership row in state left, so launches do not re-queue.

    The membership check counts any state, so a voluntary leaver is not synced on every launch.
    """
    ctx, course = _launch_course(connector)
    learner = _mirror_learner(connector, course, "left@example.edu")
    course.refresh_from_db()
    Membership.objects.filter(organization_id=course.space_id, user=learner).update(
        state=Membership.State.LEFT
    )

    note_launch(ctx, user=learner)

    assert not SyncJob.objects.filter(course=course).exists()


@pytest.mark.django_db
def test_launch_by_a_learner_with_an_inactive_mirror_row_queues_a_sync(
    connector: Connector,
) -> None:
    """An inactive mirror row is not a visible enrolment, so the launch still syncs."""
    ctx, course = _launch_course(connector)
    learner = _mirror_learner(connector, course, "lapsed@example.edu", is_active=False)

    note_launch(ctx, user=learner)

    assert SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED).count() == 1


@pytest.mark.django_db
def test_launch_without_a_user_does_not_requeue_a_fresh_course(connector: Connector) -> None:
    """The pre-login launch has no user yet, so it keeps the 15-minute rule and queues nothing."""
    ctx, course = _launch_course(connector)

    note_launch(ctx)

    assert not SyncJob.objects.filter(course=course).exists()


@pytest.mark.django_db
def test_launch_after_a_recent_failure_does_not_requeue(connector: Connector) -> None:
    """A failed sync in the window stops the launch re-queue, so a broken LMS is not hammered."""
    ctx, course = _launch_course(connector)
    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.FAILED,
        not_before=now,
        finished_at=now,
        error_code="upstream_error",
    )
    learner = User.objects.create_user(email="failing@example.edu", display_name="Failing")

    note_launch(ctx, user=learner)

    assert not SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED).exists()


@pytest.mark.django_db
def test_repeated_launches_queue_one_sync(connector: Connector) -> None:
    """The queued-job constraint keeps repeated launches to a single queued sync."""
    if not connection.features.supports_nulls_distinct_unique_constraints:
        pytest.skip("requires PostgreSQL >= 15: SQLite does not enforce queued dedupe here")
    ctx, course = _launch_course(connector)
    learner = User.objects.create_user(email="twice@example.edu", display_name="Twice")
    _link_learner(connector, learner, "twice-id")

    note_launch(ctx, user=learner)
    note_launch(ctx, user=learner)

    assert SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED).count() == 1


@pytest.mark.django_db
def test_launch_by_a_learner_without_a_login_never_queues_a_user_sync(
    connector: Connector,
) -> None:
    """A learner with no ProviderAccount is never mapped by a sync, so launches queue nothing."""
    ctx, course = _launch_course(connector)
    learner = User.objects.create_user(email="no-login@example.edu", display_name="No Login")

    for _ in range(3):
        note_launch(ctx, user=learner)

    assert not SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).exists()


@pytest.mark.django_db
def test_launch_by_a_learner_linked_to_another_provider_never_queues_a_user_sync(
    connector: Connector,
) -> None:
    """Only a login on the connector's own login provider counts, because sync maps through it."""
    ctx, course = _launch_course(connector)
    other_provider = LoginProvider.objects.create(
        kind="openedx",
        name="Other LMS",
        base_url="https://other.example.edu",
        client_id="other-client",
        client_secret_env="OTHER_LMS_SECRET",
    )
    learner = User.objects.create_user(email="other-login@example.edu", display_name="Other")
    ProviderAccount.objects.create(
        provider=other_provider, external_user_id="other-id", user=learner
    )

    note_launch(ctx, user=learner)

    assert not SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).exists()


@pytest.mark.django_db
def test_never_mappable_linked_learner_queues_at_most_one_sync_per_window(
    connector: Connector,
) -> None:
    """A learner with a login but no roster row gets one launch sync per window, not per launch.

    Each launch runs after the previous sync drained. The first finished sync did not map the
    learner, so the next launches inside the retry window queue nothing. After the window, one
    more sync is allowed.
    """
    ctx, course = _launch_course(connector)
    learner = User.objects.create_user(email="unmapped@example.edu", display_name="Unmapped")
    now = timezone.now()
    _link_learner(connector, learner, "unmapped-id", created_at=now - datetime.timedelta(days=1))

    for _ in range(5):
        note_launch(ctx, user=learner)
        _drain_launch_jobs(course, timezone.now())

    assert SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).count() == 1

    with CaptureQueriesContext(connection) as captured:
        note_launch(ctx, user=learner)
    assert len(captured.captured_queries) <= 2

    SyncJob.objects.filter(course=course).update(finished_at=now - datetime.timedelta(minutes=6))
    Course.objects.filter(pk=course.pk).update(synced_at=now - datetime.timedelta(minutes=6))

    note_launch(ctx, user=learner)

    assert SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).count() == 2


@pytest.mark.django_db
def test_learner_linked_after_an_unrelated_sync_still_queues_a_sync(connector: Connector) -> None:
    """A sync that finished before the learner linked never tried them, so the launch queues one."""
    ctx, course = _launch_course(connector)
    finished = timezone.now() - datetime.timedelta(minutes=2)
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        not_before=finished,
        finished_at=finished,
    )
    Course.objects.filter(pk=course.pk).update(synced_at=finished)
    learner = User.objects.create_user(email="late-link@example.edu", display_name="Late Link")
    _link_learner(connector, learner, "late-link-id")

    note_launch(ctx, user=learner)

    queued = SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED)
    assert queued.count() == 1
    assert queued.get().reason == SyncJob.Reason.LAUNCH


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_launches_by_one_unmapped_learner_queue_one_sync(
    connector: Connector, race: Any
) -> None:
    """Two launches that both pass the debounce check still leave one queued launch sync."""
    if not connection.features.supports_nulls_distinct_unique_constraints:
        pytest.skip("requires PostgreSQL >= 15: the queued dedupe uses nulls_distinct=False")
    ctx, course = _launch_course(connector)
    learner = User.objects.create_user(email="race@example.edu", display_name="Race")
    _link_learner(
        connector,
        learner,
        "race-id",
        created_at=timezone.now() - datetime.timedelta(days=1),
    )

    outcomes = race(
        lambda: note_launch(ctx, user=learner),
        lambda: note_launch(ctx, user=learner),
    )

    assert outcomes == [None, None]
    assert SyncJob.objects.filter(course=course, status=SyncJob.Status.QUEUED).count() == 1


@pytest.mark.django_db
def test_launch_by_a_mirrored_learner_stays_within_the_query_budget(
    connector: Connector,
) -> None:
    """The mirror check rides on the course lookup, so a steady-state launch is still one query."""
    ctx, course = _launch_course(connector)
    learner = _mirror_learner(connector, course, "budget@example.edu")

    with CaptureQueriesContext(connection) as captured:
        note_launch(ctx, user=learner)

    assert len(captured.captured_queries) <= 3


@pytest.mark.django_db
def test_note_launch_context_linked_to_other_course_does_not_crash(
    connector: Connector,
) -> None:
    """A launch whose context already belongs to another course is ignored, never a 500."""
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-linked-elsewhere",
        title="Linked Elsewhere",
        label="LNK",
    )
    Course.objects.create(
        connector=connector,
        external_id="course-other-key",
        tracked=True,
        lti_context=ctx,
    )

    note_launch(ctx)

    assert not Course.objects.filter(external_id="course-linked-elsewhere").exists()
    assert not SyncJob.objects.filter(reason=SyncJob.Reason.LAUNCH).exists()


@pytest.mark.django_db
def test_note_launch_insert_race_is_silent(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the insert loses a race and no row is visible afterwards, the launch still succeeds."""
    from django.db import IntegrityError

    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-concurrent-race-101",
        title="Concurrent Race Course",
        label="RACE101",
    )

    def racing_create(*args: Any, **kwargs: Any) -> Course:
        raise IntegrityError("duplicate key value violates unique constraint")

    monkeypatch.setattr(Course.objects, "create", racing_create)

    note_launch(ctx)
    assert not SyncJob.objects.filter(reason=SyncJob.Reason.LAUNCH).exists()


@pytest.mark.django_db
def test_permanent_failure_backoff_no_infinite_enqueue(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed shrink does not mark the course synced, but enqueue skips it until retry time."""
    from engage.connectors.services import enqueue_due

    now = timezone.now()

    for i in range(25):
        ext_u = ExternalUser.objects.create(
            connector=connector,
            external_user_id=f"shrink_u_{i}",
            username=f"shrink_u_{i}",
        )
        Enrollment.objects.create(
            course=course,
            external_user=ext_u,
            role="learner",
            is_active=True,
            first_seen_at=now,
        )

    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username=f"shrink_u_{i}", external_user_id=f"shrink_u_{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(5)
    ]
    adapter = FakeConnectorAdapter(course=remote_c, enrollments=enrollments)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )

    result = sync_course(job)
    assert result.status == "failed"
    assert result.error_code == "suspicious_shrink"

    course.refresh_from_db()
    assert course.synced_at is None

    enqueued = enqueue_due(now=now)
    assert not any(j.course_id == course.id for j in enqueued)


@pytest.mark.django_db
def test_sync_course_duplicate_groups_deduplication(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify raw_groups with duplicate (kind, external_id) are deduplicated without crashing."""
    now = timezone.now()
    remote_c = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username="student1", external_user_id="s1"),
            role="learner",
            is_active=True,
        )
    ]
    duplicate_groups = [
        RemoteGroup(
            kind="cohort",
            external_id="group-dup-1",
            name="Cohort Dup A",
            members=(RemoteMember(username="student1", external_user_id="s1"),),
        ),
        RemoteGroup(
            kind="cohort",
            external_id="group-dup-1",
            name="Cohort Dup B",
            members=(RemoteMember(username="student1", external_user_id="s1"),),
        ),
    ]
    adapter = FakeConnectorAdapter(
        course=remote_c, enrollments=enrollments, groups=duplicate_groups
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )

    res = sync_course(job)
    assert res.status == "succeeded"
    assert res.counters["groups_synced"] == 1
    assert (
        CourseGroup.objects.filter(course=course, kind="cohort", external_id="group-dup-1").count()
        == 1
    )


@pytest.mark.django_db
def test_reconcile_spaces_evaluates_lock_queryset(
    course: Course,
) -> None:
    """Verify reconcile_spaces executes select_for_update query."""
    from engage.connectors.services import SpaceChanges, reconcile_spaces
    from engage.organizations.models import Organization

    org1 = Organization.objects.create(name="Course Org", slug="course-org")
    org2 = Organization.objects.create(name="Group Org", slug="group-org")

    course.space = org1
    course.save(update_fields=["space"])

    CourseGroup.objects.create(
        course=course,
        kind="cohort",
        external_id="grp-lock-1",
        name="Lock Group",
        space=org2,
    )

    with CaptureQueriesContext(connection) as ctx:
        result = reconcile_spaces(course)

    assert isinstance(result, SpaceChanges)
    org_queries = [
        q["sql"] for q in ctx.captured_queries if "organizations_organization" in q["sql"].lower()
    ]
    assert len(org_queries) > 0


@pytest.mark.django_db
def test_reconcile_program_space_evaluates_lock_queryset(
    connector: Connector,
) -> None:
    """Verify reconcile_program_space executes select_for_update query."""
    from engage.connectors.models import Program
    from engage.connectors.services import SpaceChanges, reconcile_program_space
    from engage.organizations.models import Organization

    space = Organization.objects.create(name="Program Org", slug="program-org")
    program = Program.objects.create(
        name="Test Program",
        space=space,
    )

    with CaptureQueriesContext(connection) as ctx:
        result = reconcile_program_space(program)

    assert isinstance(result, SpaceChanges)
    org_queries = [
        q["sql"] for q in ctx.captured_queries if "organizations_organization" in q["sql"].lower()
    ]
    assert len(org_queries) > 0


@pytest.mark.django_db
def test_continue_view_redirect_to_oauth_calls_note_launch(
    client: Any, connector: Connector
) -> None:
    """Verify continue_view calls note_launch before redirecting to OAuth provider."""
    from engage.lti.models import PendingLaunch
    from engage.lti.services import CORRELATION_COOKIE, _digest, append_correlation_binding

    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=connector.login_provider,
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])

    dep = LTIDeployment.objects.create(
        registration=reg,
        deployment_id="dep-oauth-1",
    )
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-oauth-launch-1",
        title="OAuth Launch Course",
    )
    token = "test-token-12345"
    correlation = "test-corr-12345"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=reg,
        deployment=dep,
        context=ctx,
        subject="sub-1",
        expires_at=timezone.now() + datetime.timedelta(minutes=5),
    )

    client.cookies[CORRELATION_COOKIE] = append_correlation_binding("", correlation)

    response = client.get(f"/lti/continue/{token}/")
    assert response.status_code == 302
    assert "https://lms.example.edu" in response["Location"]

    course = Course.objects.filter(connector=connector, external_id=ctx.context_id).first()
    assert course is not None
    assert course.tracked is True
    assert SyncJob.objects.filter(course=course, reason=SyncJob.Reason.LAUNCH).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_connector_empty_queue_ok(
    connector: Connector,
) -> None:
    """Verify engage_doctor prints [OK] when connector job queue is empty and healthy."""
    from io import StringIO

    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    output = out.getvalue()
    assert f"Connector '{connector.name}': job queue healthy." in output


@pytest.mark.django_db
def test_link_external_users_for_enqueues_launch_job(connector: Connector, course: Course) -> None:
    """Verify link_external_users_for enqueues launch job even if synced_at was recent."""
    user = User.objects.create_user(email="newuser@example.edu")
    account = ProviderAccount.objects.create(
        provider=connector.login_provider,
        user=user,
        external_user_id="ext-user-1",
    )
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="ext-user-1",
        user=None,
    )
    Enrollment.objects.create(
        course=course,
        external_user=ext_user,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    now = timezone.now()
    # Course was synced 15 min ago (well within 6h interval, but past 5m debounce)
    course.synced_at = now - datetime.timedelta(minutes=15)
    course.save(update_fields=["synced_at"])

    updated = link_external_users_for(account)
    assert updated == 1
    ext_user.refresh_from_db()
    assert ext_user.user == user

    # A LAUNCH SyncJob should be queued
    job = SyncJob.objects.filter(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
    ).first()
    assert job is not None

    # Calling again within 5 min debounce threshold does not enqueue a duplicate job
    course.synced_at = now - datetime.timedelta(minutes=2)
    course.save(update_fields=["synced_at"])
    SyncJob.objects.filter(id=job.id).delete()

    link_external_users_for(account)
    assert not SyncJob.objects.filter(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
    ).exists()


@pytest.mark.django_db
def test_stale_group_detection_duplicate_external_id_different_kind(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify stale group detection matches on (kind, external_id) instead of just external_id."""
    sec = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.SECTION,
        external_id="group-42",
        name="Section 42",
    )
    cohort = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="group-42",
        name="Cohort 42",
    )
    ensure_space(sec)
    ensure_space(cohort)
    assert sec.space is not None
    assert cohort.space is not None
    assert sec.space.status == Organization.Status.ACTIVE
    assert cohort.space.status == Organization.Status.ACTIVE

    # Upstream only returns Section 42; Cohort 42 was deleted upstream
    remote_sec = RemoteGroup(
        external_id="group-42",
        kind="section",
        name="Section 42",
        members=[],
    )
    remote_course = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code="CS101",
        starts_at=None,
        ends_at=None,
    )
    adapter = FakeConnectorAdapter(
        course=remote_course,
        enrollments=[],
        groups=[remote_sec],
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    res = sync_course(job)
    assert res.status == "succeeded"

    # Section 42 should still exist
    assert CourseGroup.objects.filter(id=sec.id).exists()
    sec.refresh_from_db()
    assert sec.space is not None
    assert sec.space.status == Organization.Status.ACTIVE

    # Cohort 42 should have been deleted, and its space archived
    assert not CourseGroup.objects.filter(id=cohort.id).exists()
    cohort_space = Organization.objects.get(pk=cohort.space_id)
    assert cohort_space.status == Organization.Status.ARCHIVED


def _running_job(connector: Connector, course: Course) -> SyncJob:
    """Create a RUNNING sync job for a course, as the worker would have claimed it."""
    return SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )


def _remote_course(course: Course, **overrides: Any) -> RemoteCourse:
    """Build the upstream view of a course, with optional field overrides."""
    values: dict[str, Any] = {
        "external_id": course.external_id,
        "title": course.title,
        "short_code": course.short_code,
        "starts_at": None,
        "ends_at": None,
    }
    values.update(overrides)
    return RemoteCourse(**values)


def _learners(prefix: str, count: int) -> list[RemoteEnrollment]:
    """Build active learner enrolments with predictable usernames and ids."""
    return [
        RemoteEnrollment(
            member=RemoteMember(username=f"{prefix}{i}", external_user_id=f"{prefix}-id-{i}"),
            role="learner",
            is_active=True,
        )
        for i in range(count)
    ]


def _mirror_write_statements(captured: CaptureQueriesContext) -> list[str]:
    """Return write statements that touch mirror, membership or space tables.

    The ProviderAccount link UPDATE runs on every sync and matches no rows once linked, so it
    is not counted as a write.

    Args:
        captured: Queries captured while a sync ran.

    Returns:
        SQL of each INSERT, UPDATE or DELETE that changes a mirror table.
    """
    from engage.organizations.models import Membership, Organization

    tables = [
        ExternalUser,
        Enrollment,
        CourseGroup,
        CourseGroupMembership,
        Organization,
        Membership,
    ]
    names = [f'"{model._meta.db_table}"' for model in tables]
    writes: list[str] = []
    for query in captured.captured_queries:
        sql = query["sql"].lstrip()
        if not sql.upper().startswith(("INSERT", "UPDATE", "DELETE")):
            continue
        if not any(name in sql for name in names):
            continue
        if sql.upper().startswith("UPDATE") and 'SET "user_id"' in sql:
            continue
        writes.append(sql)
    return writes


@pytest.mark.django_db
def test_unchanged_rerun_writes_no_mirror_or_membership_rows(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rerun of an unchanged snapshot writes no mirror, membership or space rows."""
    adapter = FakeConnectorAdapter(
        course=_remote_course(course),
        enrollments=_learners("idem", 5),
        groups=[
            RemoteGroup(
                kind="cohort",
                external_id="cohort-1",
                name="Cohort A",
                members=(RemoteMember(username="idem0", external_user_id="idem-id-0"),),
            )
        ],
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    assert sync_course(_running_job(connector, course)).status == "succeeded"

    with CaptureQueriesContext(connection) as captured:
        result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert _mirror_write_statements(captured) == []


@pytest.mark.django_db
def test_already_inactive_enrollment_keeps_its_ended_at(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale rerun of an inactive enrolment refreshes last_seen_at but keeps ended_at."""
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("end", 1))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    sync_course(_running_job(connector, course))

    adapter._enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username="end0", external_user_id="end-id-0"),
            role="learner",
            is_active=False,
        )
    ]
    sync_course(_running_job(connector, course))
    ended_at = Enrollment.objects.get(course=course).ended_at
    assert ended_at is not None

    Enrollment.objects.filter(course=course).update(
        last_seen_at=timezone.now() - datetime.timedelta(days=2)
    )
    sync_course(_running_job(connector, course))

    assert Enrollment.objects.get(course=course).ended_at == ended_at


@pytest.mark.django_db
def test_active_to_inactive_transition_is_counted_and_queues_program_job(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enrolment arriving inactive counts as a deactivation and re-syncs its program."""
    from engage.connectors.models import Program

    program = Program.objects.create(name="Pathway")
    program.courses.add(course)
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("tr", 1))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    sync_course(_running_job(connector, course))

    adapter._enrollments = [
        RemoteEnrollment(
            member=RemoteMember(username="tr0", external_user_id="tr-id-0"),
            role="learner",
            is_active=False,
        )
    ]
    result = sync_course(_running_job(connector, course))

    assert result.counters["enrollments_deactivated"] == 1
    assert SyncJob.objects.filter(
        program=program, status=SyncJob.Status.QUEUED, course__isnull=True
    ).exists()


@pytest.mark.django_db
def test_too_large_course_is_not_refetched_on_every_tick(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A too-large failure leaves synced_at alone and waits one sync interval before retrying."""
    from engage.connectors.services import enqueue_due

    monkeypatch.setattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 5, raising=False)
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("big", 10))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    now = timezone.now()
    queued = next(j for j in enqueue_due(now=now) if j.course_id == course.id)
    job = claim_next_job("worker-test", now=now)
    assert job is not None
    assert job.id == queued.id
    assert sync_course(job).error_code == "too_large"

    course.refresh_from_db()
    assert course.synced_at is None
    assert not any(
        j.course_id == course.id for j in enqueue_due(now=now + datetime.timedelta(minutes=5))
    )
    assert any(j.course_id == course.id for j in enqueue_due(now=now + datetime.timedelta(hours=7)))


@pytest.mark.django_db
def test_archived_course_missing_upstream_stays_archived_and_retention_fires(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A miss on an archived course keeps it archived and its updated_at, so retention runs."""
    from io import StringIO

    Course.objects.filter(pk=course.pk).update(status=Course.Status.ARCHIVED)
    course.refresh_from_db()
    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: FakeConnectorAdapter(course=None),
    )
    sync_course(_running_job(connector, course))
    course.refresh_from_db()
    assert course.status == Course.Status.ARCHIVED
    archived_at = course.updated_at

    sync_course(_running_job(connector, course))
    course.refresh_from_db()
    assert course.status == Course.Status.ARCHIVED
    assert course.updated_at == archived_at

    Course.objects.filter(pk=course.pk).update(
        updated_at=timezone.now() - datetime.timedelta(days=60)
    )
    call_command("engage_purge_expired", stdout=StringIO())
    assert not Course.objects.filter(pk=course.pk).exists()


@pytest.mark.django_db
def test_archived_course_rerun_keeps_status_and_updated_at(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archived course stays archived on every sync and its updated_at does not move."""
    now = timezone.now()
    adapter = FakeConnectorAdapter(
        course=_remote_course(course, ends_at=now - datetime.timedelta(days=400)),
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    sync_course(_running_job(connector, course))
    course.refresh_from_db()
    assert course.status == Course.Status.ARCHIVED
    archived_at = course.updated_at

    sync_course(_running_job(connector, course))
    course.refresh_from_db()

    assert course.status == Course.Status.ARCHIVED
    assert course.updated_at == archived_at


@pytest.mark.django_db
def test_archive_needs_consecutive_misses_over_seven_days(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A miss streak is cleared by any successful sync, so one later miss only marks missing."""
    now = timezone.now()
    course.status = Course.Status.MISSING
    course.missing_since = now - datetime.timedelta(days=8)
    course.save(update_fields=["status", "missing_since"])

    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: FakeConnectorAdapter(course=_remote_course(course), enrollments=[]),
    )
    sync_course(_running_job(connector, course))
    course.refresh_from_db()
    assert course.missing_since is None
    assert course.status == Course.Status.ACTIVE

    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: FakeConnectorAdapter(course=None),
    )
    sync_course(_running_job(connector, course))
    course.refresh_from_db()
    assert course.status == Course.Status.MISSING
    assert course.missing_since is not None


@pytest.mark.django_db
def test_space_is_reactivated_when_archived_course_returns(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A course that comes back from ARCHIVED gets its archived space back."""
    space = ensure_space(course)
    course.status = Course.Status.ARCHIVED
    course.missing_since = timezone.now() - datetime.timedelta(days=8)
    course.save(update_fields=["status", "missing_since"])
    Organization.objects.filter(pk=space.pk).update(status=Organization.Status.ARCHIVED)

    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: FakeConnectorAdapter(course=_remote_course(course), enrollments=[]),
    )
    sync_course(_running_job(connector, course))

    space.refresh_from_db()
    assert space.status == Organization.Status.ACTIVE


@pytest.mark.django_db
def test_claim_skips_queued_job_while_its_course_is_running(
    connector: Connector, course: Course
) -> None:
    """A second job for a course waits while the first is RUNNING; other jobs still claim."""
    from engage.connectors.models import Program

    other = Course.objects.create(connector=connector, external_id="course-other", tracked=True)
    program = Program.objects.create(name="Busy pathway")
    now = timezone.now()
    _running_job(connector, course)
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    queued_other = SyncJob.objects.create(
        connector=connector,
        course=other,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    # A program job has no course, so the NOT IN exclusion must not hide it (NULL semantics).
    program_job = SyncJob.objects.create(
        connector=connector,
        program=program,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    first = claim_next_job("worker-1", now=now)
    second = claim_next_job("worker-1", now=now)
    assert first is not None and second is not None
    assert {first.pk, second.pk} == {queued_other.pk, program_job.pk}
    assert claim_next_job("worker-1", now=now) is None


@pytest.mark.django_db(transaction=True)
def test_postgres_sync_query_count_is_constant_for_10_and_2000_rows(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL: the same number of statements syncs 10 and 2,000 enrolments."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL: SQLite splits bulk writes by its parameter limit")
    small = Course.objects.create(connector=connector, external_id="course-small", tracked=True)
    large = Course.objects.create(connector=connector, external_id="course-large", tracked=True)
    group_members = lambda n: tuple(  # noqa: E731
        RemoteMember(username=f"{n}{i}", external_user_id=f"{n}-id-{i}") for i in range(3)
    )
    counts: dict[str, int] = {}
    for course_obj, size, prefix in ((small, 10, "s"), (large, 2000, "l")):
        adapter = FakeConnectorAdapter(
            course=_remote_course(course_obj),
            enrollments=_learners(prefix, size),
            groups=[
                RemoteGroup(
                    kind="cohort",
                    external_id="cohort-1",
                    name="Cohort",
                    members=group_members(prefix),
                )
            ],
        )
        monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn, a=adapter: a)
        with CaptureQueriesContext(connection) as captured:
            sync_course(_running_job(connector, course_obj))
        counts[prefix] = len(captured)

    assert counts["s"] == counts["l"], counts


class _MultiCourseAdapter:
    """Serve several courses from one adapter, for concurrent syncs of different courses."""

    def __init__(self, courses: dict[str, tuple[RemoteCourse, list[RemoteEnrollment]]]) -> None:
        self._courses = courses

    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.ENROLLMENTS, Capability.GROUPS, Capability.COURSE_STAFF})

    def get_course(self, external_id: str) -> RemoteCourse | None:
        entry = self._courses.get(external_id)
        return entry[0] if entry else None

    def iter_enrollments(self, external_id: str) -> Any:
        yield from self._courses[external_id][1]

    def iter_groups(self, external_id: str) -> Any:
        yield from ()

    def resolve_user_ids(self, usernames: Any) -> dict[str, str]:
        return {}

    def check(self) -> list[str]:
        return []


@pytest.mark.django_db(transaction=True)
def test_postgres_two_course_syncs_sharing_a_program_do_not_deadlock(
    connector: Connector, race: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two course syncs that share a program run concurrently with no deadlock and a correct
    program membership."""
    from django.db import connection

    from engage.connectors.models import Program
    from engage.connectors.services import reconcile_program_space
    from engage.organizations.models import Membership

    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    program = Program.objects.create(name="Shared pathway")
    course_a = Course.objects.create(connector=connector, external_id="course-a", tracked=True)
    course_b = Course.objects.create(connector=connector, external_id="course-b", tracked=True)
    program.courses.add(course_a, course_b)

    shared = _learners("sh", 5)
    only_a = _learners("aa", 2)
    only_b = _learners("bb", 2)
    linked_users = []
    for enrollment in shared + only_a + only_b:
        user = User.objects.create_user(email=f"{enrollment.member.external_user_id}@example.edu")
        ExternalUser.objects.create(
            connector=connector,
            external_user_id=enrollment.member.external_user_id,
            username=enrollment.member.username,
            user=user,
        )
        linked_users.append(user)

    adapter = _MultiCourseAdapter(
        {
            "course-a": (_remote_course(course_a), shared + only_a),
            "course-b": (_remote_course(course_b), shared + only_b),
        }
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job_a = _running_job(connector, course_a)
    job_b = _running_job(connector, course_b)

    outcomes = race(lambda: sync_course(job_a), lambda: sync_course(job_b))

    assert outcomes == [None, None]
    reconcile_program_space(program)
    members = set(
        Membership.objects.filter(
            organization_id=program.space_id, state=Membership.State.ACTIVE
        ).values_list("user_id", flat=True)
    )
    assert members == {user.pk for user in linked_users}


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_warns_when_a_due_job_waits_past_the_threshold(connector: Connector) -> None:
    """A due queued job that nobody claimed for 2 sync intervals means no worker is running."""
    from io import StringIO

    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now - 3 * connector.sync_interval,
    )
    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    assert "sync worker not running" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_does_not_alarm_on_a_retry_parked_by_backoff(connector: Connector) -> None:
    """A retry that is not due yet is not a stale queue, however old its row is."""
    from io import StringIO

    now = timezone.now()
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now + datetime.timedelta(hours=2),
    )
    SyncJob.objects.filter(pk=job.pk).update(created_at=now - 3 * connector.sync_interval)
    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    assert "sync worker not running" not in out.getvalue()


@pytest.mark.django_db
def test_sync_counts_enrolments_without_a_local_account_as_pending(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An LMS enrolment with no Engage login yet is counted as pending, not skipped silently.

    The account ids resolve, so unresolved_users stays 0. Linking a login later drops the count.
    """
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("pa", 3))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    first = sync_course(_running_job(connector, course))

    assert first.status == "succeeded"
    assert first.counters["pending_accounts"] == 3
    assert first.counters["unresolved_users"] == 0

    user = User.objects.create_user(email="pa0@example.edu", display_name="Pat")
    ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="pa-id-0",
        user=user,
        username="pa0",
    )
    second = sync_course(_running_job(connector, course))

    assert second.counters["pending_accounts"] == 2


@pytest.mark.django_db
def test_engage_sync_loop_touches_the_heartbeat_file(
    connector: Connector, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The worker loop writes its heartbeat file, which the container healthcheck reads by age."""
    import os
    import signal
    import time
    from io import StringIO

    from engage.connectors.management.commands import engage_sync

    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setattr(engage_sync, "WORKER_HEARTBEAT_PATH", str(heartbeat))
    course = Course.objects.create(connector=connector, external_id="hb-1", tracked=True)
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )

    class SignalDuringJob(FakeConnectorAdapter):
        """Stops the loop after the first job starts, so the loop exits on its own."""

        def get_course(self, external_id: str) -> RemoteCourse | None:
            os.kill(os.getpid(), signal.SIGTERM)
            return _remote_course(course)

    adapter = SignalDuringJob(course=None)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    try:
        call_command("engage_sync", "--loop", "--interval", "1", stdout=StringIO())
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    assert heartbeat.exists()
    assert time.time() - heartbeat.stat().st_mtime < 60


@pytest.mark.django_db
def test_engage_sync_loop_finishes_current_job_then_exits_on_sigterm(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SIGTERM during a job lets that job finish, starts no new one, and ends the loop."""
    import os
    import signal
    import time
    from io import StringIO

    first_course = Course.objects.create(connector=connector, external_id="loop-1", tracked=True)
    second_course = Course.objects.create(connector=connector, external_id="loop-2", tracked=True)
    now = timezone.now()
    first = SyncJob.objects.create(
        connector=connector,
        course=first_course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    second = SyncJob.objects.create(
        connector=connector,
        course=second_course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    class SignalDuringFirstJob(FakeConnectorAdapter):
        """Delivers SIGTERM to this process while the first job is in flight."""

        sent = False

        def get_course(self, external_id: str) -> RemoteCourse | None:
            if not SignalDuringFirstJob.sent:
                SignalDuringFirstJob.sent = True
                os.kill(os.getpid(), signal.SIGTERM)
            return _remote_course(first_course)

    adapter = SignalDuringFirstJob(course=None)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    out = StringIO()
    try:
        call_command("engage_sync", "--loop", "--interval", "1", stdout=out)
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == SyncJob.Status.SUCCEEDED
    assert second.status == SyncJob.Status.QUEUED
    assert "Sync worker stopped." in out.getvalue()


@pytest.mark.django_db(transaction=True)
def test_postgres_two_workers_never_claim_the_same_job(connector: Connector, race: Any) -> None:
    """Two workers racing for one queued job: exactly one claims it."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    now = timezone.now()
    course = Course.objects.create(connector=connector, external_id="claim-race", tracked=True)
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    claimed: list[SyncJob | None] = []

    def claim(worker: str) -> Any:
        def run() -> None:
            claimed.append(claim_next_job(worker, now=now))

        return run

    outcomes = race(claim("worker-a"), claim("worker-b"))

    assert outcomes == [None, None]
    winners = [job for job in claimed if job is not None]
    assert len(winners) == 1
    assert SyncJob.objects.get(pk=winners[0].pk).status == SyncJob.Status.RUNNING


@pytest.mark.django_db(transaction=True)
def test_postgres_two_workers_claim_two_courses_in_parallel(
    connector: Connector, race: Any
) -> None:
    """Two workers and two courses: each worker claims a different job."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    now = timezone.now()
    for index in range(2):
        course = Course.objects.create(
            connector=connector, external_id=f"claim-pair-{index}", tracked=True
        )
        SyncJob.objects.create(
            connector=connector,
            course=course,
            reason=SyncJob.Reason.SCHEDULE,
            status=SyncJob.Status.QUEUED,
            not_before=now,
        )
    claimed: list[SyncJob | None] = []

    def claim(worker: str) -> Any:
        def run() -> None:
            claimed.append(claim_next_job(worker, now=now))

        return run

    outcomes = race(claim("worker-a"), claim("worker-b"))

    assert outcomes == [None, None]
    winners = [job for job in claimed if job is not None]
    assert len(winners) == 2
    assert len({job.pk for job in winners}) == 2


@pytest.mark.django_db
def test_claim_and_sync_skip_disabled_connector(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disabled connector's queued job is never claimed, and a claimed one skips the LMS."""
    from engage.connectors import services

    now = timezone.now()
    queued_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    connector.enabled = False
    connector.save(update_fields=["enabled"])
    assert claim_next_job("worker-test", now=now) is None
    queued_job.refresh_from_db()
    assert queued_job.status == SyncJob.Status.QUEUED

    # A job claimed before the disable is skipped without any upstream call.
    queued_job.status = SyncJob.Status.RUNNING
    queued_job.claimed_at = now
    queued_job.save(update_fields=["status", "claimed_at"])

    def _no_adapter(_connector: Connector) -> None:
        raise AssertionError("a disabled connector must not reach its LMS adapter")

    monkeypatch.setattr(services, "get_adapter", _no_adapter)
    result = sync_course(queued_job)

    queued_job.refresh_from_db()
    assert result.status == "skipped"
    assert result.error_code == "connector_disabled"
    assert queued_job.status == SyncJob.Status.SKIPPED
    assert queued_job.error_code == "connector_disabled"
    assert queued_job.finished_at is not None


ROSTER_ENDPOINT = "POST /courses/{course_key}/instructor/api/list_course_role_members"


def _lms_response(status: int, body: Any = None) -> requests.Response:
    """Build a buffered JSON response as the mocked LMS session returns it."""
    resp = requests.Response()
    resp.status_code = status
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    resp._content = payload
    resp.raw = io.BytesIO(payload)
    resp.headers["Content-Type"] = "application/json"
    return resp


class _RefusingAdapter(FakeConnectorAdapter):
    """Adapter whose course fetch is refused with a 401 on the roster endpoint."""

    def get_course(self, external_id: str) -> RemoteCourse | None:
        raise ConnectorHttpError("auth_failed", status_code=401, endpoint=ROSTER_ENDPOINT)


def test_sync_failure_detail_names_status_and_endpoint_but_no_secret(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused roster call records status and endpoint, never a token, secret or course key."""
    cache.clear()
    issued = {"jwt": "SECRET-JWT-TOKEN-8842", "bearer": "SECRET-OPAQUE-TOKEN-1190"}

    def lms(**kwargs: Any) -> requests.Response:
        path = urlsplit(kwargs["url"]).path
        if path == "/oauth2/access_token":
            kind = "jwt" if kwargs["data"].get("token_type") == "jwt" else "bearer"
            token_type = "JWT" if kind == "jwt" else "Bearer"
            body = {"access_token": issued[kind], "token_type": token_type, "expires_in": 3600}
            return _lms_response(200, body)
        if path.endswith("/instructor/api/list_course_role_members"):
            return _lms_response(401)
        if path.startswith("/api/courses/v1/courses/"):
            body = {"id": course.external_id, "name": "Intro", "number": "CS101"}
            return _lms_response(200, body)
        raise AssertionError(f"unexpected request {path}")

    session = MagicMock(spec=requests.Session)
    session.request.side_effect = lms
    adapter = OpenEdxConnectorAdapter(
        connector, client=ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=session)
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = _running_job(connector, course)

    result = sync_course(job)

    job.refresh_from_db()
    assert result.status == "failed"
    assert job.error_code == "auth_failed"
    assert job.error_detail == f"HTTP 401 {ROSTER_ENDPOINT}"
    assert result.error_detail == job.error_detail
    for secret in (*issued.values(), connector.client_secret, course.external_id):
        assert secret not in job.error_detail


def test_sync_failure_detail_for_network_error_drops_the_url(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transport error keeps the endpoint and class name, not the URL with the username."""
    cache.clear()
    monkeypatch.setattr("engage.connectors.http.time.sleep", lambda _seconds: None)

    def lms(**kwargs: Any) -> requests.Response:
        path = urlsplit(kwargs["url"]).path
        if path == "/oauth2/access_token":
            return _lms_response(200, {"access_token": "t", "expires_in": 3600})
        if path.startswith("/api/courses/v1/courses/"):
            return _lms_response(
                200, {"id": course.external_id, "name": "Intro", "number": "CS101"}
            )
        if path == "/api/user/v1/accounts":
            raise requests.exceptions.ConnectionError(
                "Max retries exceeded with url: /api/user/v1/accounts?username=alice-secret-user"
            )
        if path.endswith("/instructor/api/list_course_role_members"):
            rolename = kwargs["json"]["rolename"]
            body = {"course_id": "x", rolename: [], "count": 0, "num_pages": 1, "current_page": 1}
            return _lms_response(200, body)
        if path.startswith("/api/enrollment/v1/enrollments"):
            return _lms_response(
                200, {"results": [{"user": "alice-secret-user", "is_active": True}], "next": None}
            )
        if path.startswith("/api/cohorts/v1/courses/"):
            return _lms_response(200, [])
        if path == "/api/team/v0/teams/":
            return _lms_response(200, {"results": [], "next": None})
        raise AssertionError(f"unexpected request {path}")

    session = MagicMock(spec=requests.Session)
    session.request.side_effect = lms
    adapter = OpenEdxConnectorAdapter(
        connector, client=ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=session)
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = _running_job(connector, course)

    result = sync_course(job)

    job.refresh_from_db()
    assert result.status == "failed"
    assert job.error_detail == "GET /api/user/v1/accounts (ConnectionError)"
    assert "alice-secret-user" not in job.error_detail


def test_sync_failure_detail_for_unexpected_exception_is_the_class_name(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpected exception records only its class name, never its message."""

    class _BrokenGroupsAdapter(FakeConnectorAdapter):
        def iter_groups(self, course_external_id: str) -> Any:
            raise KeyError("alice-secret-user")

    remote_course = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    adapter = _BrokenGroupsAdapter(course=remote_course, enrollments=[])
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = _running_job(connector, course)

    result = sync_course(job)

    job.refresh_from_db()
    assert result.error_code == "upstream_error"
    assert job.error_detail == "KeyError"
    assert "alice-secret-user" not in job.error_detail


def test_sync_failure_detail_is_bounded_to_500_characters(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored detail never exceeds the 500-character column bound."""

    class _HugeEndpointAdapter(FakeConnectorAdapter):
        def get_course(self, external_id: str) -> RemoteCourse | None:
            raise ConnectorHttpError(
                "upstream_error", status_code=500, endpoint="GET /" + "a" * 900
            )

    monkeypatch.setattr(
        "engage.connectors.services.get_adapter", lambda conn: _HugeEndpointAdapter()
    )
    job = _running_job(connector, course)

    sync_course(job)

    job.refresh_from_db()
    assert len(job.error_detail) == 500
    assert job.error_detail.startswith("HTTP 500 GET /aaaa")


def test_successful_run_clears_the_previous_failure_detail(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that succeeds on a later attempt does not keep the detail of the failed attempt."""
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: _RefusingAdapter())
    job = _running_job(connector, course)
    sync_course(job)
    job.refresh_from_db()
    assert job.error_detail == f"HTTP 401 {ROSTER_ENDPOINT}"

    remote_course = RemoteCourse(
        external_id=course.external_id,
        title=course.title,
        short_code=course.short_code,
        starts_at=None,
        ends_at=None,
    )
    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: FakeConnectorAdapter(course=remote_course, enrollments=[]),
    )
    job.status = SyncJob.Status.RUNNING
    job.save(update_fields=["status"])

    result = sync_course(job)

    job.refresh_from_db()
    assert result.status == "succeeded"
    assert job.error_code == ""
    assert job.error_detail == ""


def test_engage_sync_worker_line_shows_the_failure_detail(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker log line names the failure and its detail, not only the empty counters."""
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: _RefusingAdapter())
    course.synced_at = timezone.now() - datetime.timedelta(hours=10)
    course.save(update_fields=["synced_at"])

    out = io.StringIO()
    call_command("engage_sync", "--once", stdout=out)

    assert f"failed [auth_failed] (HTTP 401 {ROSTER_ENDPOINT}): {{}}" in out.getvalue()


def test_engage_sync_course_error_names_the_failure_detail(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed --course run prints the detail, and the command error carries it too."""
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: _RefusingAdapter())
    out = io.StringIO()

    with pytest.raises(CommandError, match=r"auth_failed \(HTTP 401 POST /courses/"):
        call_command("engage_sync", "--course", str(course.id), stdout=out)
    assert f"[auth_failed] (HTTP 401 {ROSTER_ENDPOINT})" in out.getvalue()


DOCTOR_FAILING_DETAIL = (
    "HTTP 401 POST /courses/{course_key}/instructor/api/list_course_role_members"
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "attempts", "error_code", "warns"),
    [
        pytest.param("queued", 3, "auth_failed", True, id="retry-backoff-after-three-attempts"),
        pytest.param("failed", 5, "too_large", True, id="latest-job-failed"),
        pytest.param("queued", 1, "auth_failed", False, id="first-retry-is-transient"),
        pytest.param("queued", 3, "", False, id="no-error-recorded"),
        pytest.param("skipped", 3, "upstream_error", False, id="superseded"),
    ],
)
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_names_courses_whose_latest_job_keeps_failing(
    connector: Connector,
    course: Course,
    status: str,
    attempts: int,
    error_code: str,
    warns: bool,
) -> None:
    """A course whose latest sync job keeps failing is named, and the queue is not called healthy.

    A job that succeeded, is superseded, or has only one transient failure is not named.
    """
    from io import StringIO

    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=status,
        attempts=attempts,
        error_code=error_code,
        error_detail=DOCTOR_FAILING_DETAIL if error_code else "",
        not_before=timezone.now() + datetime.timedelta(minutes=8),
        finished_at=timezone.now() if status in {"failed", "skipped"} else None,
    )
    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    output = out.getvalue()

    if warns:
        assert "failing repeatedly" in output
        assert f"{course.external_id} ({status}, {attempts} attempts" in output
        assert "job queue healthy" not in output
    else:
        assert "failing repeatedly" not in output
        assert f"Connector '{connector.name}': job queue healthy." in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_shows_the_stored_detail_for_a_failing_course(
    connector: Connector, course: Course
) -> None:
    """The warning carries the stored failure detail, so the operator sees endpoint and status."""
    from io import StringIO

    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status="queued",
        attempts=3,
        error_code="auth_failed",
        error_detail=DOCTOR_FAILING_DETAIL,
        not_before=timezone.now() + datetime.timedelta(minutes=8),
    )
    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    assert f"error auth_failed: {DOCTOR_FAILING_DETAIL})" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_does_not_name_a_course_that_succeeded_after_failing(
    connector: Connector, course: Course
) -> None:
    """An older failure does not count once a newer job for the same course has succeeded."""
    from io import StringIO

    now = timezone.now()
    older = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status="failed",
        attempts=5,
        error_code="auth_failed",
        finished_at=now,
    )
    SyncJob.objects.filter(pk=older.pk).update(created_at=now - datetime.timedelta(hours=7))
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status="succeeded",
        attempts=0,
        finished_at=now,
    )
    out = StringIO()
    call_command("engage_doctor", "--skip-network", stdout=out)
    output = out.getvalue()
    assert "failing repeatedly" not in output
    assert f"Connector '{connector.name}': job queue healthy." in output


def _fail_apply_with_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the apply phase raise after its first writes, as an unexpected data error would."""

    def fail(*args: Any, **kwargs: Any) -> None:
        raise ValidationError("sentinel text that must never reach the job row")

    monkeypatch.setattr("engage.connectors.services.reconcile_spaces", fail)


@pytest.mark.django_db
def test_apply_phase_exception_rolls_back_and_requeues_as_apply_error(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An apply-phase exception rolls back every write and records a retryable apply_error."""
    now = timezone.now()
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("ap", 2))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    _fail_apply_with_validation_error(monkeypatch)
    job = _running_job(connector, course)

    result = sync_course(job)

    assert result.status == "failed"
    assert result.error_code == "apply_error"
    assert result.error_detail == "ValidationError"
    job.refresh_from_db()
    assert job.status == SyncJob.Status.QUEUED
    assert job.attempts == 1
    assert job.error_code == "apply_error"
    assert job.error_detail == "ValidationError"
    assert job.not_before > now
    assert "sentinel" not in job.error_detail
    # The apply transaction was rolled back: no mirror rows, and the course was not marked synced.
    assert not Enrollment.objects.filter(course=course).exists()
    assert not ExternalUser.objects.filter(connector=connector).exists()
    course.refresh_from_db()
    assert course.synced_at is None


@pytest.mark.django_db
def test_engage_sync_once_survives_an_apply_phase_exception(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one-shot worker records the apply failure and exits cleanly instead of crashing."""
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=_learners("ao", 2))
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    _fail_apply_with_validation_error(monkeypatch)
    SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )

    call_command("engage_sync", "--once", stdout=io.StringIO())

    job = SyncJob.objects.get(course=course)
    assert job.status == SyncJob.Status.QUEUED
    assert job.error_code == "apply_error"


@pytest.mark.django_db
def test_engage_sync_once_fails_a_raising_program_job_and_keeps_draining(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program job that raises is failed and requeued, and the next queued job still runs.

    Before this, the exception escaped the command and left the job RUNNING, so the one-shot
    worker crashed and the claim sat until the hung-job recovery.
    """
    from engage.connectors.models import Program
    from engage.connectors.services import reconcile_program_space

    broken = Program.objects.create(name="Broken pathway")
    healthy = Program.objects.create(name="Healthy pathway")
    now = timezone.now()
    broken_job = SyncJob.objects.create(
        connector=connector,
        program=broken,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    healthy_job = SyncJob.objects.create(
        connector=connector,
        program=healthy,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    real_reconcile = reconcile_program_space

    def reconcile(program: Program) -> Any:
        if program.pk == broken.pk:
            raise RuntimeError("sentinel text with learner@example.com must not be stored")
        return real_reconcile(program)

    monkeypatch.setattr(
        "engage.connectors.management.commands.engage_sync.reconcile_program_space", reconcile
    )

    out = io.StringIO()
    call_command("engage_sync", "--once", stdout=out)

    broken_job.refresh_from_db()
    assert broken_job.status == SyncJob.Status.QUEUED
    assert broken_job.attempts == 1
    assert broken_job.error_code == "apply_error"
    assert broken_job.error_detail == "RuntimeError"
    assert broken_job.not_before > now
    assert "learner@example.com" not in broken_job.error_detail
    healthy_job.refresh_from_db()
    assert healthy_job.status == SyncJob.Status.SUCCEEDED
    assert "Job" in out.getvalue() and "failed [apply_error]" in out.getvalue()


@pytest.mark.django_db
def test_engage_sync_once_fails_a_raising_discovery_job_without_its_message(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A discovery job whose catalogue fetch raises is failed as upstream_error, PII-free."""
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )

    def discover(conn: Connector) -> list[Course]:
        raise RuntimeError("GET https://lms.example/api?username=alice-secret-user failed")

    monkeypatch.setattr("engage.connectors.services.discover_courses", discover)

    call_command("engage_sync", "--once", stdout=io.StringIO())

    job.refresh_from_db()
    assert job.status == SyncJob.Status.QUEUED
    assert job.attempts == 1
    assert job.error_code == "upstream_error"
    assert job.error_detail == "RuntimeError"
    assert "alice-secret-user" not in job.error_detail


@pytest.mark.django_db
def test_engage_sync_once_keeps_a_connector_error_code_for_a_discovery_job(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A discovery job whose fetch raises ConnectorHttpError keeps that error code, as courses do.

    too_large is terminal on the course path, so it must be terminal here too.
    """
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )

    def discover(conn: Connector) -> list[Course]:
        raise ConnectorHttpError("too_large", message="catalogue exceeds the page cap")

    monkeypatch.setattr("engage.connectors.services.discover_courses", discover)

    call_command("engage_sync", "--once", stdout=io.StringIO())

    job.refresh_from_db()
    assert job.status == SyncJob.Status.FAILED
    assert job.error_code == "too_large"


@pytest.mark.django_db
def test_long_course_title_syncs_and_its_space_name_fits_the_field(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 400-character title is valid on Course (max 500) but not on Organization (max 255)."""
    long_title = "T" * 400
    adapter = FakeConnectorAdapter(
        course=_remote_course(course, title=long_title),
        enrollments=_learners("lt", 2),
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    course.refresh_from_db()
    assert course.title == long_title
    assert course.space is not None
    assert len(course.space.name) == 255


class _ReclaimDuringFetchAdapter(FakeConnectorAdapter):
    """Runs a callback in the fetch phase, as if another worker reclaimed the job meanwhile."""

    def __init__(self, on_fetch: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._on_fetch = on_fetch

    def get_course(self, external_id: str) -> RemoteCourse | None:
        self._on_fetch()
        return super().get_course(external_id)


def _requeue_and_reclaim_as_another_worker(now: datetime.datetime) -> None:
    """Act as hung-job recovery followed by a second worker that claims the requeued job."""
    assert claim_next_job("worker-b", now=now) is None
    assert claim_next_job("worker-b", now=now + datetime.timedelta(minutes=3)) is not None


@pytest.mark.django_db
def test_reclaimed_worker_does_not_apply_its_snapshot(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow worker reclaimed during its fetch commits nothing and leaves the new claim alone."""
    now = timezone.now()
    stale_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now - datetime.timedelta(minutes=45),
    )
    adapter = _ReclaimDuringFetchAdapter(
        on_fetch=lambda: _requeue_and_reclaim_as_another_worker(now),
        course=_remote_course(course),
        enrollments=_learners("sw", 2),
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(stale_job)

    assert result.status == "skipped"
    assert result.error_code == "superseded_claim"
    assert not Enrollment.objects.filter(course=course).exists()
    course.refresh_from_db()
    assert course.synced_at is None
    stale_job.refresh_from_db()
    assert stale_job.status == SyncJob.Status.RUNNING
    assert stale_job.claimed_at == now + datetime.timedelta(minutes=3)


@pytest.mark.django_db
def test_reclaimed_worker_failure_does_not_overwrite_the_new_claim(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reclaimed worker whose fetch fails must not requeue the job over the newer claim."""
    now = timezone.now()
    stale_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now - datetime.timedelta(minutes=45),
    )
    adapter = _ReclaimDuringFetchAdapter(
        on_fetch=lambda: _requeue_and_reclaim_as_another_worker(now),
        course=_remote_course(course),
        enrollments=_learners("sf", 2),
        fail_with_http_error="upstream_error",
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(stale_job)

    assert result.status == "skipped"
    assert result.error_code == "superseded_claim"
    stale_job.refresh_from_db()
    assert stale_job.status == SyncJob.Status.RUNNING
    assert stale_job.claimed_at == now + datetime.timedelta(minutes=3)
    # Only the reclaim's own requeue counted: the stale worker added no attempt.
    assert stale_job.attempts == 1
    assert stale_job.error_code == ""


def _seed_active_enrollments(connector: Connector, course: Course, prefix: str, count: int) -> None:
    """Mirror active learners that match the _learners(prefix, count) roster."""
    for i in range(count):
        ext_user = ExternalUser.objects.create(
            connector=connector,
            external_user_id=f"{prefix}-id-{i}",
            username=f"{prefix}{i}",
        )
        Enrollment.objects.create(course=course, external_user=ext_user, role="learner")


@pytest.mark.django_db
def test_empty_roster_is_refused_until_allow_shrink(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A roster that comes back empty must not drain an existing course (3 < 20 active)."""
    _seed_active_enrollments(connector, course, "er", 3)
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=[])
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    job = _running_job(connector, course)
    result = sync_course(job)

    assert result.status == "failed"
    assert result.error_code == "suspicious_empty"
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 3
    job.refresh_from_db()
    assert job.status == SyncJob.Status.FAILED

    result = sync_course(_running_job(connector, course), allow_shrink=True)
    assert result.status == "succeeded"
    assert Enrollment.objects.filter(course=course, is_active=True).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "groups_response",
    [
        pytest.param("emptied", id="cohort-still-listed-with-no-members"),
        pytest.param("vanished", id="groups-endpoint-returns-nothing"),
    ],
)
def test_group_memberships_are_not_drained_by_an_empty_group_response(
    connector: Connector,
    course: Course,
    groups_response: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Group members that all disappear from the group response are refused, not removed."""
    _seed_active_enrollments(connector, course, "gd", 2)
    cohort = CourseGroup.objects.create(
        course=course, kind=CourseGroup.Kind.COHORT, external_id="cohort-1", name="Cohort"
    )
    CourseGroupMembership.objects.create(
        group=cohort,
        enrollment=Enrollment.objects.get(course=course, external_user__username="gd0"),
    )
    groups: list[RemoteGroup] = []
    if groups_response == "emptied":
        groups = [RemoteGroup(kind="cohort", external_id="cohort-1", name="Cohort", members=())]
    adapter = FakeConnectorAdapter(
        course=_remote_course(course),
        enrollments=_learners("gd", 2),
        groups=groups,
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "failed"
    assert result.error_code == "suspicious_empty"
    assert CourseGroupMembership.objects.filter(group=cohort).count() == 1


class _ResolveSpyAdapter(FakeConnectorAdapter):
    """Records every accounts lookup, so a test can assert which usernames were resolved."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.resolve_calls: list[list[str]] = []

    def resolve_user_ids(self, usernames: Any) -> dict[str, str]:
        self.resolve_calls.append(sorted(usernames))
        return super().resolve_user_ids(usernames)


def _linked_learner(
    connector: Connector, course: Course, *, ext_id: str, username: str, seen: datetime.datetime
) -> tuple[User, ExternalUser]:
    """Create a linked Engage user whose LMS identity is already mirrored and enrolled."""
    user = User.objects.create_user(email=f"{username}@example.edu", display_name=username)
    ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id=ext_id, user=user
    )
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id=ext_id,
        username=username,
        user=user,
        last_seen_at=seen,
    )
    Enrollment.objects.create(course=course, external_user=ext_user, role="learner")
    return user, ext_user


def _active_external_ids(course: Course) -> set[str]:
    """Return the LMS ids of a course's active enrolments."""
    return set(
        Enrollment.objects.filter(course=course, is_active=True).values_list(
            "external_user__external_user_id", flat=True
        )
    )


@pytest.mark.django_db
def test_reused_username_does_not_keep_the_previous_holders_account(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A username freed by a retired account must resolve to its new holder, not the old id."""
    now = timezone.now()
    old_user, _ = _linked_learner(
        connector, course, ext_id="101", username="sam", seen=now - datetime.timedelta(days=2)
    )
    new_user = User.objects.create_user(email="new-sam@example.edu", display_name="New Sam")
    ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id="202", user=new_user
    )
    adapter = _ResolveSpyAdapter(
        course=_remote_course(course),
        enrollments=[
            RemoteEnrollment(member=RemoteMember(username="sam"), role="learner", is_active=True)
        ],
        resolved_users={"sam": "202"},
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert adapter.resolve_calls == [["sam"]]
    assert _active_external_ids(course) == {"202"}
    assert not Membership.objects.filter(user=old_user, state=Membership.State.ACTIVE).exists()


@pytest.mark.django_db
def test_renamed_learner_keeps_the_same_account(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A renamed learner is found by id, so the mirror row and the linked account move with it."""
    now = timezone.now()
    bob, _ = _linked_learner(
        connector, course, ext_id="102", username="bob", seen=now - datetime.timedelta(hours=1)
    )
    adapter = _ResolveSpyAdapter(
        course=_remote_course(course),
        enrollments=[
            RemoteEnrollment(member=RemoteMember(username="robert"), role="learner", is_active=True)
        ],
        resolved_users={"robert": "102"},
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert _active_external_ids(course) == {"102"}
    row = ExternalUser.objects.get(connector=connector, external_user_id="102")
    assert row.username == "robert"
    assert row.user_id == bob.pk
    assert ExternalUser.objects.filter(connector=connector).count() == 1


@pytest.mark.django_db
def test_rename_and_reuse_in_one_sync_map_each_username_to_its_own_id(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bob renamed to robert while a new learner took the name bob: each name gets its own id."""
    now = timezone.now()
    _linked_learner(
        connector, course, ext_id="102", username="bob", seen=now - datetime.timedelta(hours=1)
    )
    new_bob = User.objects.create_user(email="new-bob@example.edu", display_name="New Bob")
    ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id="555", user=new_bob
    )
    adapter = _ResolveSpyAdapter(
        course=_remote_course(course),
        enrollments=[
            RemoteEnrollment(
                member=RemoteMember(username="robert"), role="learner", is_active=True
            ),
            RemoteEnrollment(member=RemoteMember(username="bob"), role="learner", is_active=True),
        ],
        resolved_users={"robert": "102", "bob": "555"},
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert _active_external_ids(course) == {"102", "555"}
    assert (
        ExternalUser.objects.get(connector=connector, external_user_id="555").user_id == new_bob.pk
    )
    assert (
        ExternalUser.objects.get(connector=connector, external_user_id="102").username == "robert"
    )


@pytest.mark.django_db
def test_ambiguous_username_is_resolved_rather_than_guessed(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two stored rows share one username, so the accounts endpoint decides, not the sort order."""
    now = timezone.now()
    for ext_id in ("900", "1000"):
        ExternalUser.objects.create(
            connector=connector, external_user_id=ext_id, username="ann", last_seen_at=now
        )
    adapter = _ResolveSpyAdapter(
        course=_remote_course(course),
        enrollments=[
            RemoteEnrollment(member=RemoteMember(username="ann"), role="learner", is_active=True)
        ],
        resolved_users={"ann": "1000"},
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert adapter.resolve_calls == [["ann"]]
    assert _active_external_ids(course) == {"1000"}


@pytest.mark.django_db
def test_recently_seen_learner_is_not_resolved_again(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A learner refreshed yesterday keeps its mapping, so routine syncs make no accounts calls."""
    now = timezone.now()
    _linked_learner(
        connector, course, ext_id="303", username="pat", seen=now - datetime.timedelta(days=1)
    )
    adapter = _ResolveSpyAdapter(
        course=_remote_course(course),
        enrollments=[
            RemoteEnrollment(member=RemoteMember(username="pat"), role="learner", is_active=True)
        ],
    )
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    assert adapter.resolve_calls == []
    assert _active_external_ids(course) == {"303"}


@pytest.mark.django_db(transaction=True)
def test_postgres_stale_group_archive_locks_the_space_before_writing_it(
    connector: Connector, course: Course, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL: a stale group's space is row-locked, in order, before the apply writes it.

    Organization rows come first in the documented lock order, so the apply must lock every
    space it owns before it archives one. An UPDATE that runs first can deadlock with a sync that
    holds that space's lock and waits on another.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    group = CourseGroup.objects.create(
        course=course, kind=CourseGroup.Kind.COHORT, external_id="cohort-gone", name="Gone"
    )
    ensure_space(group)
    group.refresh_from_db()
    space_pk = group.space_id
    adapter = FakeConnectorAdapter(course=_remote_course(course), enrollments=[], groups=[])
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)

    with CaptureQueriesContext(connection) as captured:
        result = sync_course(_running_job(connector, course))

    assert result.status == "succeeded"
    statements = [q["sql"] for q in captured.captured_queries]
    org_writes = [
        i
        for i, sql in enumerate(statements)
        if sql.startswith('UPDATE "organizations_organization"')
    ]
    org_locks = [
        i
        for i, sql in enumerate(statements)
        if "FOR UPDATE" in sql and '"organizations_organization"' in sql
    ]
    assert org_writes, "the stale group's space should have been archived"
    assert org_locks and org_locks[0] < org_writes[0], (
        f"first organization write (statement {org_writes[0]}) ran before the first "
        f"organization lock (statement {org_locks[0] if org_locks else None})"
    )
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_note_launch_auto_provisions_lti_nrps_and_enqueues_sync() -> None:
    """When no connector exists on registration and NRPS URL is set, note_launch provisions it."""
    reg = LTIRegistration.objects.create(
        issuer="https://canvas.nrps.edu",
        client_id="nrps-client",
        auth_login_url="https://canvas.nrps.edu/auth",
        auth_token_url="https://canvas.nrps.edu/token",
        platform_jwks_url="https://canvas.nrps.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-99",
        title="Auto NRPS Course",
        label="ANC99",
        nrps_memberships_url="https://canvas.nrps.edu/api/lti/courses/99/names_and_roles",
        nrps_versions=["2.0"],
    )

    note_launch(ctx)

    conn = Connector.objects.get(registration=reg, kind=Connector.Kind.LTI_NRPS)
    course = Course.objects.get(connector=conn, lti_context=ctx)
    assert course.external_id == "dep-1:course-99"
    assert course.tracked is True
    assert course.title == "Auto NRPS Course"
    assert course.short_code == "ANC99"
    assert SyncJob.objects.filter(
        connector=conn, course=course, reason=SyncJob.Reason.LAUNCH, status=SyncJob.Status.QUEUED
    ).exists()


@pytest.mark.django_db
def test_canvas_note_launch_uses_mapped_id_and_skips_unmapped_context() -> None:
    """Canvas launch tracking uses the substituted course ID, never opaque context.id."""
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-course-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        platform_family="canvas",
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="canvas-1")
    connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas launch tracking",
        registration=registration,
        base_url="https://school.instructure.com",
        client_id="canvas-api-client",
        client_secret_env="CANVAS_CONNECTOR_SECRET",
        auto_track_launched_courses=True,
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="opaque-canvas-context",
        title="Canvas course",
        label="CC42",
    )

    note_launch(context)

    assert not Course.objects.filter(connector=connector).exists()
    assert not Course.objects.filter(external_id=context.context_id).exists()

    context.lms_course_id = "42"
    context.save(update_fields=["lms_course_id"])
    note_launch(context)

    course = Course.objects.get(connector=connector, external_id="42")
    assert course.lti_context == context
    assert not Course.objects.filter(connector=connector, external_id=context.context_id).exists()


@pytest.mark.django_db
def test_canvas_note_launch_handover_waits_for_mapped_id() -> None:
    """NRPS stays linked without a Canvas ID and transfers to the mapped native course."""
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-handover-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        platform_family="canvas",
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="canvas-2")
    nrps_connector = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="Canvas NRPS",
        registration=registration,
        base_url=registration.issuer,
        auto_track_launched_courses=True,
    )
    canvas_connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas API",
        registration=registration,
        base_url="https://school.instructure.com",
        client_id="canvas-api-client",
        client_secret_env="CANVAS_HANDOVER_SECRET",
        auto_track_launched_courses=True,
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="opaque-handover-context",
        title="Canvas handover course",
        label="CH42",
        nrps_memberships_url="https://school.instructure.com/api/lti/courses/42/names_and_roles",
        nrps_versions=["2.0"],
    )
    nrps_course = Course.objects.create(
        connector=nrps_connector,
        external_id="canvas-2:opaque-handover-context",
        title=context.title,
        lti_context=context,
        tracked=True,
    )

    note_launch(context)

    nrps_course.refresh_from_db()
    assert nrps_course.lti_context == context
    assert not Course.objects.filter(
        connector=canvas_connector, external_id=context.context_id
    ).exists()

    context.lms_course_id = "42"
    context.save(update_fields=["lms_course_id"])
    note_launch(context)

    native_course = Course.objects.get(connector=canvas_connector, external_id="42")
    nrps_course.refresh_from_db()
    assert native_course.lti_context == context
    assert nrps_course.lti_context is None
    assert nrps_course.tracked is False


@pytest.mark.django_db
@pytest.mark.parametrize("status_code", [401, 403])
def test_canvas_course_auth_failure_does_not_mark_course_missing(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    """Canvas metadata authorization errors fail the job without changing course status."""
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id=f"canvas-sync-{status_code}",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name=f"Canvas sync {status_code}",
        registration=registration,
        base_url=f"https://school{status_code}.instructure.com",
        client_id="canvas-api-client",
        client_secret_env="CANVAS_SYNC_SECRET",
    )
    course = Course.objects.create(
        connector=connector,
        external_id="42",
        title="A course",
        tracked=True,
    )

    class RefusingCanvasAdapter(FakeConnectorAdapter):
        """Raise an authorization response from the Canvas course endpoint."""

        def get_course(self, external_id: str) -> RemoteCourse | None:
            raise ConnectorHttpError(
                "auth_failed" if status_code == 401 else "forbidden",
                status_code=status_code,
                endpoint="/api/v1/courses/{course_id}",
            )

    monkeypatch.setattr(
        "engage.connectors.services.get_adapter", lambda _connector: RefusingCanvasAdapter()
    )
    result = sync_course(_running_job(connector, course))

    course.refresh_from_db()
    assert result.status == "failed"
    assert result.error_code == ("auth_failed" if status_code == 401 else "forbidden")
    assert course.status == Course.Status.ACTIVE
    assert course.missing_since is None


@pytest.mark.django_db
def test_note_launch_skips_nrps_auto_provision_when_disabled_native_connector_exists(
    test_login_provider: LoginProvider,
) -> None:
    """A disabled native connector on the registration blocks LTI_NRPS auto-provisioning."""
    reg = LTIRegistration.objects.create(
        issuer="https://disabled-native.edu",
        client_id="client-dn",
        auth_login_url="https://disabled-native.edu/auth",
        auth_token_url="https://disabled-native.edu/token",
        platform_jwks_url="https://disabled-native.edu/jwks",
    )
    Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Disabled Native",
        login_provider=test_login_provider,
        registration=reg,
        base_url="https://disabled-native.edu",
        client_id="c1",
        client_secret_env="SECRET_DN",
        enabled=False,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-1",
        nrps_memberships_url="https://disabled-native.edu/nrps/1",
        nrps_versions=["2.0"],
    )

    note_launch(ctx)

    assert not Connector.objects.filter(kind=Connector.Kind.LTI_NRPS).exists()
    assert not Course.objects.exists()


@pytest.mark.django_db
def test_native_connector_handover_transfers_lti_context_and_space_from_nrps(
    test_login_provider: LoginProvider,
) -> None:
    """Native course launch or reconcile detaches LTI_NRPS course and adopts its space."""
    reg = LTIRegistration.objects.create(
        issuer="https://handover.edu",
        client_id="client-ho",
        auth_login_url="https://handover.edu/auth",
        auth_token_url="https://handover.edu/token",
        platform_jwks_url="https://handover.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx1 = LTIContext.objects.create(
        deployment=dep,
        context_id="course-ho-1",
        title="Handover Course 1",
        label="HO1",
        nrps_memberships_url="https://handover.edu/nrps/1",
        nrps_versions=["2.0"],
    )
    ctx2 = LTIContext.objects.create(
        deployment=dep,
        context_id="course-ho-2",
        title="Handover Course 2",
        label="HO2",
        nrps_memberships_url="https://handover.edu/nrps/2",
        nrps_versions=["2.0"],
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="NRPS",
        registration=reg,
        base_url="https://handover.edu",
    )
    nrps_c1 = Course.objects.create(
        connector=nrps_conn, external_id="dep-1:course-ho-1", lti_context=ctx1, tracked=True
    )
    space1 = ensure_space(nrps_c1)

    nrps_c2 = Course.objects.create(
        connector=nrps_conn, external_id="dep-1:course-ho-2", lti_context=ctx2, tracked=True
    )
    space2 = ensure_space(nrps_c2)

    native_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Native Open edX",
        login_provider=test_login_provider,
        registration=reg,
        base_url="https://handover.edu",
        client_id="native-c",
        client_secret_env="NATIVE_SECRET",
        enabled=True,
    )

    # Case 1: handover via note_launch (native course created on launch, adopts space1)
    note_launch(ctx1)
    nrps_c1.refresh_from_db()
    native_c1 = Course.objects.get(connector=native_conn, external_id="course-ho-1")
    assert nrps_c1.lti_context is None
    assert nrps_c1.tracked is False
    assert nrps_c1.space is None
    assert native_c1.lti_context == ctx1
    assert native_c1.space == space1

    # Case 2: handover via reconcile_spaces when native course already has its own space
    native_c2 = Course.objects.create(
        connector=native_conn, external_id="course-ho-2", tracked=True
    )
    native_space2 = ensure_space(native_c2)
    reconcile_spaces(native_c2)

    nrps_c2.refresh_from_db()
    native_c2.refresh_from_db()
    space2.refresh_from_db()
    assert nrps_c2.lti_context is None
    assert nrps_c2.tracked is False
    assert nrps_c2.space is None
    assert native_c2.lti_context == ctx2
    assert native_c2.space == native_space2
    assert space2.status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_note_launch_detached_nrps_course_with_disabled_native_holder_does_not_crash(
    test_login_provider: LoginProvider,
) -> None:
    """Detached NRPS course when a disabled native course holds context never 500s."""
    reg = LTIRegistration.objects.create(
        issuer="https://conflict-nrps.edu",
        client_id="client-cn",
        auth_login_url="https://conflict-nrps.edu/auth",
        auth_token_url="https://conflict-nrps.edu/token",
        platform_jwks_url="https://conflict-nrps.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-cn-1",
        title="Conflict Course",
        label="CN1",
        nrps_memberships_url="https://conflict-nrps.edu/nrps/1",
        nrps_versions=["2.0"],
    )
    disabled_native = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Disabled Native Holder",
        login_provider=test_login_provider,
        registration=reg,
        base_url="https://conflict-nrps.edu",
        client_id="c-dn",
        client_secret_env="SECRET_DN_CN",
        enabled=False,
    )
    native_course = Course.objects.create(
        connector=disabled_native,
        external_id="course-cn-1",
        lti_context=ctx,
        tracked=True,
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="Active NRPS",
        registration=reg,
        base_url="https://conflict-nrps.edu",
        enabled=True,
        auto_track_launched_courses=True,
    )
    detached_nrps_course = Course.objects.create(
        connector=nrps_conn,
        external_id=ctx.context_id,
        lti_context=None,
        tracked=True,
    )

    note_launch(ctx)

    native_course.refresh_from_db()
    detached_nrps_course.refresh_from_db()
    assert native_course.lti_context == ctx
    assert detached_nrps_course.lti_context is None


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_native_vs_nrps_note_launch_handover(
    test_login_provider: LoginProvider,
) -> None:
    """PostgreSQL: concurrent note_launch calls hand over lti_context and space cleanly."""
    from concurrent.futures import ThreadPoolExecutor

    from django.db import close_old_connections

    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    reg = LTIRegistration.objects.create(
        issuer="https://pg-handover.edu",
        client_id="client-pg-ho",
        auth_login_url="https://pg-handover.edu/auth",
        auth_token_url="https://pg-handover.edu/token",
        platform_jwks_url="https://pg-handover.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-pg")
    ctx = LTIContext.objects.create(
        deployment=dep,
        context_id="course-pg-ho",
        title="PG Handover",
        label="PGHO",
        nrps_memberships_url="https://pg-handover.edu/nrps/1",
        nrps_versions=["2.0"],
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="NRPS PG",
        registration=reg,
        base_url="https://pg-handover.edu",
        enabled=True,
    )
    nrps_course = Course.objects.create(
        connector=nrps_conn,
        external_id="dep-pg:course-pg-ho",
        lti_context=ctx,
        tracked=True,
    )
    nrps_space = ensure_space(nrps_course)

    native_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Native PG",
        login_provider=test_login_provider,
        registration=reg,
        base_url="https://pg-handover.edu",
        client_id="native-pg",
        client_secret_env="NATIVE_PG_SECRET",
        enabled=True,
        auto_track_launched_courses=True,
    )

    barrier = threading.Barrier(2, timeout=5.0)

    def run_launch(_idx: int) -> None:
        close_old_connections()
        try:
            barrier.wait()
            note_launch(LTIContext.objects.get(pk=ctx.pk))
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(run_launch, range(2)))

    nrps_course.refresh_from_db()
    native_courses = list(Course.objects.filter(connector=native_conn, external_id="course-pg-ho"))
    assert len(native_courses) == 1
    assert nrps_course.lti_context is None
    assert nrps_course.tracked is False
    assert nrps_course.space is None
    assert native_courses[0].lti_context_id == ctx.pk
    assert native_courses[0].space_id == nrps_space.pk


@pytest.mark.django_db
def test_canvas_discovery_and_sync_hand_over_nrps_context_via_canvas_course_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canvas catalogue discovery + sync links LTI_NRPS context via canvas_course_id."""
    monkeypatch.setenv("CANVAS_HANDOVER_SYNC_TOKEN", "canvas-sync-token")
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-reconcile-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        platform_family="canvas",
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-42")
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="opaque",
        lms_course_id="42",
        title="Canvas Biology",
        label="BIO42",
        nrps_memberships_url="https://school.instructure.com/api/lti/courses/42/names_and_roles",
        nrps_versions=["2.0"],
    )
    nrps_connector = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="Canvas NRPS",
        registration=registration,
        base_url=registration.issuer,
        create_course_spaces=True,
    )
    nrps_course = Course.objects.create(
        connector=nrps_connector,
        external_id="dep-42:opaque",
        title=context.title,
        short_code=context.label,
        lti_context=context,
        tracked=True,
    )
    nrps_space = ensure_space(nrps_course)

    canvas_connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas Native",
        registration=registration,
        base_url="https://school.instructure.com",
        internal_base_url="http://canvas.internal",
        client_id="canvas-api-client",
        client_secret_env="CANVAS_HANDOVER_SYNC_TOKEN",
        create_course_spaces=True,
        auto_track_launched_courses=False,
        enabled=True,
    )

    def fake_response(payload: Any) -> requests.Response:
        resp = requests.Response()
        resp.status_code = 200
        resp.headers = requests.structures.CaseInsensitiveDict({})
        resp._content = json.dumps(payload).encode("utf-8")
        resp.url = "http://canvas.internal"
        return resp

    def fake_request(_self: Any, method: str, url: str, **_kwargs: Any) -> requests.Response:
        assert method == "GET"
        if url.endswith("/api/v1/accounts/self/courses"):
            return fake_response(
                [
                    {
                        "id": 42,
                        "name": "Canvas Biology",
                        "course_code": "BIO42",
                        "workflow_state": "available",
                    }
                ]
            )
        if url.endswith("/api/v1/courses/42"):
            return fake_response(
                {
                    "id": 42,
                    "name": "Canvas Biology",
                    "course_code": "BIO42",
                    "workflow_state": "available",
                }
            )
        if url.endswith("/api/v1/courses/42/enrollments"):
            return fake_response(
                [
                    {
                        "type": "StudentEnrollment",
                        "user_id": 701,
                        "enrollment_state": "active",
                    }
                ]
            )
        if url.endswith("/api/v1/courses/42/sections"):
            return fake_response([])
        raise AssertionError(f"Unexpected Canvas URL: {url}")

    monkeypatch.setattr(requests.Session, "request", fake_request)

    discovered = discover_courses(canvas_connector)
    assert [c.external_id for c in discovered] == ["42"]
    canvas_course = discovered[0]
    assert canvas_course.lti_context is None

    track_course(canvas_connector, "42")
    job = SyncJob.objects.get(connector=canvas_connector, course=canvas_course)
    job.status = SyncJob.Status.RUNNING
    job.claimed_at = timezone.now()
    job.save(update_fields=["status", "claimed_at"])

    result = sync_course(job)
    assert result.status == "succeeded"

    canvas_course.refresh_from_db()
    nrps_course.refresh_from_db()
    assert canvas_course.lti_context == context
    assert canvas_course.space == nrps_space
    assert nrps_course.lti_context is None
    assert nrps_course.tracked is False
    assert nrps_course.space is None
    assert Organization.objects.count() == 1

    # Also verify reconcile_spaces links an unlinked LTIContext directly via canvas_course_id.
    unlinked_ctx = LTIContext.objects.create(
        deployment=deployment,
        context_id="opaque-99",
        lms_course_id="99",
        title="Canvas Chem",
    )
    chem_course = Course.objects.create(
        connector=canvas_connector,
        external_id="99",
        title="Canvas Chem",
        tracked=True,
    )
    reconcile_spaces(chem_course)
    chem_course.refresh_from_db()
    assert chem_course.lti_context == unlinked_ctx


@pytest.mark.django_db
def test_connector_adapters_external_course_id_for_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All ConnectorAdapter implementations implement external_course_id_for cleanly."""
    monkeypatch.setenv("ADAPTER_CONTRACT_SECRET", "secret")
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="contract-client",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx_with_lms_id = LTIContext.objects.create(
        deployment=dep,
        context_id="opaque-ctx",
        lms_course_id="999",
        nrps_memberships_url="https://lms.example.edu/nrps/999",
    )
    ctx_without_lms_id = LTIContext.objects.create(
        deployment=dep,
        context_id="course-v1:EdX+CS101+2026",
        lms_course_id="",
        nrps_memberships_url="",
    )

    openedx_lp = LoginProvider.objects.create(
        kind="openedx",
        name="edX",
        base_url="https://edx.example.edu",
        client_id="edx-c",
        client_secret_env="ADAPTER_CONTRACT_SECRET",
    )
    openedx_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="edX",
        login_provider=openedx_lp,
        registration=reg,
        base_url="https://edx.example.edu",
        client_id="edx-c",
        client_secret_env="ADAPTER_CONTRACT_SECRET",
    )
    moodle_conn = Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        registration=reg,
        base_url="https://lms.example.edu",
        client_secret_env="ADAPTER_CONTRACT_SECRET",
    )
    canvas_lp = LoginProvider.objects.create(
        kind="canvas",
        name="Canvas",
        base_url="https://canvas.example.edu",
        client_id="canv-c",
        client_secret_env="ADAPTER_CONTRACT_SECRET",
    )
    canvas_conn = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas",
        login_provider=canvas_lp,
        registration=reg,
        base_url="https://canvas.example.edu",
        client_id="canv-c",
        client_secret_env="ADAPTER_CONTRACT_SECRET",
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="NRPS",
        registration=reg,
        base_url="https://lms.example.edu",
    )

    assert get_adapter(openedx_conn).external_course_id_for(ctx_without_lms_id) == (
        "course-v1:EdX+CS101+2026"
    )
    assert get_adapter(moodle_conn).external_course_id_for(ctx_with_lms_id) == "opaque-ctx"
    assert get_adapter(canvas_conn).external_course_id_for(ctx_with_lms_id) == "999"
    assert get_adapter(canvas_conn).external_course_id_for(ctx_without_lms_id) is None
    assert get_adapter(nrps_conn).external_course_id_for(ctx_with_lms_id) == "dep-1:opaque-ctx"
    assert get_adapter(nrps_conn).external_course_id_for(ctx_without_lms_id) is None


@pytest.mark.django_db
def test_note_launch_refuses_to_flip_already_bound_course_lti_context(
    connector: Connector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A second deployment/context matching an already-bound Course preserves its lti_context."""
    import logging

    reg = LTIRegistration.objects.create(
        issuer="https://flip.example.edu",
        client_id="flip-client",
        auth_login_url="https://flip.example.edu/auth",
        auth_token_url="https://flip.example.edu/token",
        platform_jwks_url="https://flip.example.edu/jwks",
    )
    connector.registration = reg
    connector.save(update_fields=["registration"])
    dep1 = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    dep2 = LTIDeployment.objects.create(registration=reg, deployment_id="dep-2")
    ctx1 = LTIContext.objects.create(
        deployment=dep1, context_id="course-bound-1", title="Bound Course", label="BC1"
    )
    ctx2 = LTIContext.objects.create(
        deployment=dep2, context_id="course-bound-1", title="Other Dep Course", label="BC1"
    )
    course = Course.objects.create(
        connector=connector,
        external_id="course-bound-1",
        title="Bound Course",
        tracked=True,
        lti_context=ctx1,
    )

    with caplog.at_level(logging.WARNING, logger="engage.connectors.services"):
        note_launch(ctx2)

    course.refresh_from_db()
    assert course.lti_context == ctx1
    assert any(
        "refusing handover" in rec.message and str(course.pk) in rec.message
        for rec in caplog.records
    )

    # An untracked Course already bound to ctx1 must stay tracked=False on conflicting launch
    caplog.clear()
    course.tracked = False
    course.save(update_fields=["tracked"])
    with caplog.at_level(logging.WARNING, logger="engage.connectors.services"):
        note_launch(ctx2)

    course.refresh_from_db()
    assert course.tracked is False
    assert course.lti_context == ctx1
    assert any("refusing handover" in rec.message for rec in caplog.records)


@pytest.mark.django_db
def test_hand_over_deactivates_nrps_enrollments_and_refuses_bound_native(
    test_login_provider: LoginProvider,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Handover deactivates NRPS enrollments; bound native course refuses handover intact."""
    import logging

    from django.db import transaction

    from engage.connectors.services import _hand_over_lti_context

    reg = LTIRegistration.objects.create(
        issuer="https://ho-enroll.example.edu",
        client_id="ho-enroll-client",
        auth_login_url="https://ho-enroll.example.edu/auth",
        auth_token_url="https://ho-enroll.example.edu/token",
        platform_jwks_url="https://ho-enroll.example.edu/jwks",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx1 = LTIContext.objects.create(
        deployment=dep, context_id="course-ho-e1", title="NRPS Course", label="HOE1"
    )
    ctx2 = LTIContext.objects.create(
        deployment=dep, context_id="course-ho-e2", title="Second Context", label="HOE2"
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="NRPS",
        registration=reg,
        base_url="https://ho-enroll.example.edu",
    )
    nrps_course = Course.objects.create(
        connector=nrps_conn, external_id="dep-1:course-ho-e1", lti_context=ctx1, tracked=True
    )
    ext_user = ExternalUser.objects.create(connector=nrps_conn, external_user_id="nrps-u1")
    enrollment = Enrollment.objects.create(
        course=nrps_course, external_user=ext_user, role=Enrollment.Role.LEARNER, is_active=True
    )

    native_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Native",
        login_provider=test_login_provider,
        registration=reg,
        base_url="https://ho-enroll.example.edu",
        client_id="native-ho",
        client_secret_env="NATIVE_HO_SECRET",
        enabled=True,
    )
    native_course = Course.objects.create(
        connector=native_conn, external_id="course-ho-e1", lti_context=None, tracked=True
    )

    with transaction.atomic():
        _hand_over_lti_context(native_course, ctx1)

    nrps_course.refresh_from_db()
    native_course.refresh_from_db()
    enrollment.refresh_from_db()
    assert nrps_course.lti_context is None
    assert nrps_course.tracked is False
    assert enrollment.is_active is False
    assert enrollment.ended_at is not None
    assert native_course.lti_context == ctx1

    # Attempting to hand over a second NRPS context to the already-bound native_course refuses
    nrps_course2 = Course.objects.create(
        connector=nrps_conn, external_id="dep-1:course-ho-e2", lti_context=ctx2, tracked=True
    )
    with caplog.at_level(logging.WARNING, logger="engage.connectors.services"):
        with transaction.atomic():
            _hand_over_lti_context(native_course, ctx2)

    native_course.refresh_from_db()
    nrps_course2.refresh_from_db()
    assert native_course.lti_context == ctx1
    assert nrps_course2.lti_context == ctx2
    assert nrps_course2.tracked is True
    assert any("refusing handover" in rec.message for rec in caplog.records)


@pytest.mark.django_db
def test_note_launch_respects_nrps_auto_mirror_flag() -> None:
    """nrps_auto_mirror gates new NRPS connector/course creation while syncing existing courses."""
    reg_off = LTIRegistration.objects.create(
        issuer="https://nrps-off.example.edu",
        client_id="nrps-off-client",
        auth_login_url="https://nrps-off.example.edu/auth",
        auth_token_url="https://nrps-off.example.edu/token",
        platform_jwks_url="https://nrps-off.example.edu/jwks",
        nrps_auto_mirror=False,
    )
    dep_off = LTIDeployment.objects.create(registration=reg_off, deployment_id="dep-off")
    ctx_off = LTIContext.objects.create(
        deployment=dep_off,
        context_id="course-off-1",
        title="NRPS Disabled",
        label="OFF1",
        nrps_memberships_url="https://nrps-off.example.edu/nrps/1",
        nrps_versions=["2.0"],
    )

    note_launch(ctx_off)
    assert not Connector.objects.filter(registration=reg_off).exists()
    assert not Course.objects.filter(lti_context=ctx_off).exists()

    # Even if an LTI_NRPS connector exists, a new NRPS course is not created while disabled
    nrps_conn_off = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="Pre-existing NRPS",
        registration=reg_off,
        base_url="https://nrps-off.example.edu",
        enabled=True,
        auto_track_launched_courses=True,
    )
    note_launch(ctx_off)
    assert not Course.objects.filter(connector=nrps_conn_off).exists()

    # When nrps_auto_mirror=True, note_launch creates NRPS connector + course and queues sync;
    # toggling nrps_auto_mirror=False later keeps syncing the already-mirrored NRPS course.
    reg_on = LTIRegistration.objects.create(
        issuer="https://nrps-on.example.edu",
        client_id="nrps-on-client",
        auth_login_url="https://nrps-on.example.edu/auth",
        auth_token_url="https://nrps-on.example.edu/token",
        platform_jwks_url="https://nrps-on.example.edu/jwks",
        nrps_auto_mirror=True,
    )
    dep_on = LTIDeployment.objects.create(registration=reg_on, deployment_id="dep-on")
    ctx_on = LTIContext.objects.create(
        deployment=dep_on,
        context_id="course-on-1",
        title="NRPS Enabled",
        label="ON1",
        nrps_memberships_url="https://nrps-on.example.edu/nrps/1",
        nrps_versions=["2.0"],
    )

    note_launch(ctx_on)
    conn_on = Connector.objects.get(registration=reg_on, kind=Connector.Kind.LTI_NRPS)
    course_on = Course.objects.get(connector=conn_on, lti_context=ctx_on)
    assert SyncJob.objects.filter(course=course_on, status=SyncJob.Status.QUEUED).count() == 1

    # Disable nrps_auto_mirror and age synced_at; existing NRPS course must still queue sync
    reg_on.nrps_auto_mirror = False
    reg_on.save(update_fields=["nrps_auto_mirror"])
    SyncJob.objects.filter(course=course_on).delete()
    course_on.synced_at = timezone.now() - datetime.timedelta(minutes=30)
    course_on.save(update_fields=["synced_at"])

    note_launch(ctx_on)
    assert SyncJob.objects.filter(course=course_on, status=SyncJob.Status.QUEUED).count() == 1


@pytest.mark.django_db
def test_claim_holds_a_catalogue_job_back_while_another_one_runs(
    connector: Connector, course: Course
) -> None:
    """A queued catalogue job waits for the running one. A course job still claims."""
    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )
    catalogue = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.NUDGE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    course_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )

    assert claim_next_job("worker-b", now=now) == course_job
    assert claim_next_job("worker-b", now=now) is None

    SyncJob.objects.filter(course__isnull=True, status=SyncJob.Status.RUNNING).update(
        status=SyncJob.Status.SUCCEEDED, finished_at=now
    )
    assert claim_next_job("worker-b", now=now) == catalogue


@pytest.mark.django_db(transaction=True)
def test_postgres_two_workers_never_start_a_second_catalogue_job(
    connector: Connector, race: Any
) -> None:
    """Two workers race for a queued catalogue job while another one runs: neither claims it."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.NUDGE,
        status=SyncJob.Status.QUEUED,
        not_before=now,
    )
    claimed: list[SyncJob | None] = []

    def claim(worker: str) -> Any:
        def run() -> None:
            claimed.append(claim_next_job(worker, now=now))

        return run

    outcomes = race(claim("worker-a"), claim("worker-b"))

    assert outcomes == [None, None]
    assert claimed == [None, None]


# Slack allowed between the test's clock and the one inside request_nudge_sync.
NUDGE_TOLERANCE = datetime.timedelta(seconds=5)


@pytest.fixture
def cohorts_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the connector's catalogue job refresh site groups, as a Moodle connector does."""
    monkeypatch.setattr("engage.connectors.services._supports_site_groups", lambda conn: True)


@pytest.mark.django_db
def test_a_cohort_nudge_defers_the_catalogue_while_one_runs(
    connector: Connector, cohorts_supported: None
) -> None:
    """A cohort change during a full catalogue run is deferred, not dropped.

    The running job may have read the cohorts before the change, so one more run is queued for a
    rerun window from now. A worker still cannot start it while the first run holds the connector.
    """
    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )

    assert request_nudge_sync(connector, refresh_site_groups=True) == 1

    job = SyncJob.objects.get(status=SyncJob.Status.QUEUED)
    assert job.course_id is None
    assert abs(job.not_before - (now + CATALOGUE_RERUN_WINDOW)) < NUDGE_TOLERANCE
    assert claim_next_job("worker-a", now=now + CATALOGUE_RERUN_WINDOW) is None


@pytest.mark.django_db
def test_a_cohort_nudge_dedupes_a_queued_catalogue_during_a_run(
    connector: Connector, cohorts_supported: None
) -> None:
    """A far-future queued catalogue job is pulled to the deferred time, not duplicated."""
    now = timezone.now()
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
    )
    queued_job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=now + datetime.timedelta(hours=6),
    )

    assert request_nudge_sync(connector, refresh_site_groups=True) == 0

    queued_job.refresh_from_db()
    assert abs(queued_job.not_before - (now + CATALOGUE_RERUN_WINDOW)) < NUDGE_TOLERANCE
    assert SyncJob.objects.filter(status=SyncJob.Status.QUEUED).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("minutes_ago", "delay"),
    [(3, CATALOGUE_RERUN_WINDOW - datetime.timedelta(minutes=3)), (11, NUDGE_DELAY)],
)
def test_a_cohort_nudge_waits_for_the_catalogue_rerun_window(
    connector: Connector,
    cohorts_supported: None,
    minutes_ago: int,
    delay: datetime.timedelta,
) -> None:
    """A cohort nudge queues the catalogue for ten minutes after the last run, or a nudge delay.

    A run that finished 3 minutes ago is not rerun until 7 minutes from now. A run that finished
    11 minutes ago no longer holds the nudge back, so only the usual nudge delay applies.
    """
    now = timezone.now()
    finished = now - datetime.timedelta(minutes=minutes_ago)
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        claimed_at=finished - datetime.timedelta(minutes=1),
        finished_at=finished,
    )

    assert request_nudge_sync(connector, refresh_site_groups=True) == 1

    job = SyncJob.objects.get(status=SyncJob.Status.QUEUED)
    assert job.course_id is None
    assert abs(job.not_before - (now + delay)) < NUDGE_TOLERANCE


@pytest.mark.django_db
def test_a_nudge_pulls_a_far_future_queued_job_forward(
    connector: Connector, course: Course, cohorts_supported: None
) -> None:
    """A queued job due hours later does not swallow a nudge; it is pulled forward to nudge time."""
    later = timezone.now() + datetime.timedelta(hours=6)
    course_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=later,
    )
    catalogue_job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.QUEUED,
        not_before=later,
    )

    queued_now = request_nudge_sync(
        connector, external_course_id=course.external_id, refresh_site_groups=True
    )

    assert queued_now == 0
    for job in (course_job, catalogue_job):
        job.refresh_from_db()
        assert job.not_before <= timezone.now() + NUDGE_DELAY
    assert SyncJob.objects.filter(connector=connector, status=SyncJob.Status.QUEUED).count() == 2
