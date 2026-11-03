"""Tests for the site-group (Moodle cohort) mirror, sync, spaces, retention and deletion."""

from __future__ import annotations

import datetime
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    Enrollment,
    ExternalUser,
    SiteGroup,
    SiteGroupMembership,
    SyncJob,
)
from engage.connectors.services import (
    enqueue_due,
    set_site_group_tracked,
    sync_course,
)
from engage.identity.models import LoginProvider, ProviderAccount
from engage.organizations.models import Membership, Organization
from moodle_support import TOKEN, FakeMoodle, make_adapter, student, teacher


@pytest.fixture
def connector(db: None, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Create a Moodle connector."""
    monkeypatch.setenv("TEST_MOODLE_WS_TOKEN", TOKEN)
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url="https://moodle.example.edu",
        client_id="c",
        client_secret_env="TEST_MOODLE_SECRET",
    )
    return Connector.objects.create(
        kind=Connector.Kind.MOODLE,
        name="Moodle",
        login_provider=provider,
        base_url="https://moodle.example.edu",
        client_secret_env="TEST_MOODLE_WS_TOKEN",
    )


@pytest.fixture
def site() -> FakeMoodle:
    """Create a fake site with three cohorts."""
    fake = FakeMoodle()
    fake.cohorts = [{"id": i, "name": f"Cohort {i}"} for i in (1, 2, 3)]
    fake.cohort_members = {1: [4, 5, 3], 2: [6], 3: [4]}
    return fake


def run_catalogue(
    connector: Connector, site: FakeMoodle, mp: pytest.MonkeyPatch, **kwargs: Any
) -> Any:
    """Run a catalogue job against the fake site.

    Args:
        connector: Connector to sync.
        site: Fake Moodle.
        mp: Monkeypatch fixture.
        **kwargs: Extra sync_course arguments.

    Returns:
        The SyncResult.
    """
    adapter = make_adapter(connector, site)
    mp.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    return sync_course(job, **kwargs)


def login(connector: Connector, external_id: str, email: str) -> User:
    """Create an Engage user bound to a Moodle id through the provider."""
    user = User.objects.create_user(email=email, display_name=email)
    ProviderAccount.objects.create(
        provider=connector.login_provider, external_user_id=external_id, user=user, username=email
    )
    return user


def track(group_external_id: str, connector: Connector) -> SiteGroup:
    """Mark a mirrored cohort as tracked."""
    group = SiteGroup.objects.get(connector=connector, external_id=group_external_id)
    group.tracked = True
    group.save(update_fields=["tracked"])
    return group


@pytest.mark.django_db
def test_first_sync_mirrors_names_only_and_fetches_no_members(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Untracked cohorts are listed by name; no member is fetched or stored."""
    result = run_catalogue(connector, site, monkeypatch)
    assert result.status == "succeeded"
    assert SiteGroup.objects.filter(connector=connector, tracked=False).count() == 3
    assert not SiteGroupMembership.objects.exists()
    assert not ExternalUser.objects.exists()
    assert "core_cohort_get_cohort_members" not in [c["wsfunction"] for c in site.calls]


@pytest.mark.django_db
def test_only_tracked_cohorts_get_members_and_a_member_only_space(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tracked cohort mirrors its members; its space holds linked users as members only."""
    run_catalogue(connector, site, monkeypatch)
    alice = login(connector, "4", "alice@example.edu")
    teacher_user = login(connector, "3", "teacher@example.edu")
    # The teacher is course staff elsewhere, which must not make them an officer here.
    course = Course.objects.get(connector=connector, external_id="2")
    ext_teacher = ExternalUser.objects.create(
        connector=connector, external_user_id="3", user=teacher_user
    )
    Enrollment.objects.create(
        course=course, external_user=ext_teacher, role=Enrollment.Role.TEACHING_STAFF
    )
    group = track("1", connector)
    site.calls.clear()

    result = run_catalogue(connector, site, monkeypatch)
    assert result.status == "succeeded", result
    fetched = [c for c in site.calls if c["wsfunction"] == "core_cohort_get_cohort_members"]
    assert [c["cohortids[0]"] for c in fetched] == ["1"]
    assert set(
        SiteGroupMembership.objects.values_list("external_user__external_user_id", flat=True)
    ) == {"3", "4", "5"}
    group.refresh_from_db()
    assert group.space is not None
    memberships = {m.user_id: m for m in Membership.objects.filter(organization=group.space)}
    assert set(memberships) == {alice.pk, teacher_user.pk}
    assert {m.role for m in memberships.values()} == {Membership.Role.MEMBER}
    assert SiteGroup.objects.get(external_id="2").space is None


@pytest.mark.django_db
def test_removed_member_leaves_the_space_and_untracking_archives_it(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cohort member removed upstream loses the space; untracking archives the space."""
    run_catalogue(connector, site, monkeypatch)
    alice = login(connector, "4", "alice@example.edu")
    bob = login(connector, "5", "bob@example.edu")
    group = track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    group.refresh_from_db()
    assert group.space is not None
    space_pk = group.space.pk
    assert (
        Membership.objects.filter(
            organization=space_pk, user__in=[alice, bob], state=Membership.State.ACTIVE
        ).count()
        == 2
    )

    site.cohort_members[1] = [4]
    run_catalogue(connector, site, monkeypatch)
    assert not Membership.objects.filter(
        organization=space_pk, user=bob, state=Membership.State.ACTIVE
    ).exists()

    group.tracked = False
    group.save(update_fields=["tracked"])
    run_catalogue(connector, site, monkeypatch)
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ARCHIVED
    assert not SiteGroupMembership.objects.exists()


@pytest.mark.django_db
def test_cohort_deleted_upstream_is_removed_and_its_space_archived(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tracked cohort missing for over the grace period is deleted; its space is archived."""
    run_catalogue(connector, site, monkeypatch)
    login(connector, "4", "alice@example.edu")
    track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    space_pk = SiteGroup.objects.get(external_id="1").space_id
    site.cohorts = [c for c in site.cohorts if c["id"] != 1]
    # First miss: kept, with its members and active space (a partial listing must not wipe it).
    assert run_catalogue(connector, site, monkeypatch).status == "succeeded"
    assert SiteGroup.objects.filter(external_id="1").exists()
    assert SiteGroupMembership.objects.filter(site_group__external_id="1").count() == 3
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ACTIVE
    # Absent past the grace period: removed and the space archived.
    SiteGroup.objects.filter(external_id="1").update(
        synced_at=timezone.now() - datetime.timedelta(days=8)
    )
    result = run_catalogue(connector, site, monkeypatch)
    assert result.status == "succeeded"
    assert not SiteGroup.objects.filter(external_id="1").exists()
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_cohort_missing_from_members_answer_keeps_its_members(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tracked cohort absent from the members call is unknown, not empty (review 5)."""
    login(connector, "4", "u4@example.edu")
    login(connector, "6", "u6@example.edu")
    run_catalogue(connector, site, monkeypatch)
    track("1", connector)
    track("2", connector)
    run_catalogue(connector, site, monkeypatch)
    assert SiteGroupMembership.objects.filter(site_group__external_id="2").count() == 1
    site.cohorts_unanswered = {2}
    assert run_catalogue(connector, site, monkeypatch).status == "succeeded"
    assert SiteGroupMembership.objects.filter(site_group__external_id="2").count() == 1


@pytest.mark.django_db
def test_retracking_a_cohort_reactivates_its_space(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Untrack archives the space once; tracking again brings it back with its members."""
    login(connector, "4", "u4@example.edu")
    run_catalogue(connector, site, monkeypatch)
    group = track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    group.refresh_from_db()
    space = Organization.objects.get(pk=group.space_id)
    actor = User.objects.create_user(email="staff@example.edu", display_name="Staff")
    set_site_group_tracked(group, tracked=False, actor=actor)
    run_catalogue(connector, site, monkeypatch)
    space.refresh_from_db()
    assert space.status == Organization.Status.ARCHIVED
    archived_at = space.updated_at
    run_catalogue(connector, site, monkeypatch)  # a further sync must not touch it
    space.refresh_from_db()
    assert space.updated_at == archived_at
    group.refresh_from_db()
    set_site_group_tracked(group, tracked=True, actor=actor)
    run_catalogue(connector, site, monkeypatch)
    space.refresh_from_db()
    assert space.status == Organization.Status.ACTIVE
    assert Membership.objects.filter(organization=space, state="active").count() == 1


@pytest.mark.django_db
def test_empty_cohort_list_is_refused(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty answer while groups are mirrored is suspicious and changes nothing."""
    run_catalogue(connector, site, monkeypatch)
    site.cohorts = []
    result = run_catalogue(connector, site, monkeypatch)
    assert result.error_code == "suspicious_empty"
    assert SiteGroup.objects.count() == 3
    allowed = run_catalogue(connector, site, monkeypatch, allow_shrink=True)
    assert allowed.status == "succeeded"
    assert SiteGroup.objects.count() == 0


@pytest.mark.django_db
def test_all_tracked_cohorts_draining_at_once_is_refused(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every tracked cohort losing every member in one response keeps the mirror intact."""
    run_catalogue(connector, site, monkeypatch)
    track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    site.cohort_members = {1: []}
    result = run_catalogue(connector, site, monkeypatch)
    assert result.error_code == "suspicious_empty"
    assert SiteGroupMembership.objects.count() == 3


@pytest.mark.django_db
def test_moodle_error_fails_the_job_without_changes(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forbidden cohort call fails the job with the stable code."""
    run_catalogue(connector, site, monkeypatch)
    site.error = {"exception": "x", "errorcode": "nopermissions", "message": "m"}
    result = run_catalogue(connector, site, monkeypatch)
    assert result.status == "failed"
    assert result.error_code == "forbidden"
    assert SiteGroup.objects.count() == 3


@pytest.mark.django_db
def test_tracking_queues_a_catalogue_job_and_scheduler_picks_due_groups(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tracking queues a catalogue job once; enqueue_due queues one for a due tracked group."""
    run_catalogue(connector, site, monkeypatch)
    actor = User.objects.create_user(email="staff@example.edu", display_name="Staff")
    group = SiteGroup.objects.get(external_id="1")
    set_site_group_tracked(group, tracked=True, actor=actor)
    set_site_group_tracked(group, tracked=True, actor=actor)
    queued = SyncJob.objects.filter(
        connector=connector, course__isnull=True, program__isnull=True, status="queued"
    )
    assert queued.count() == 1
    queued.delete()

    SyncJob.objects.filter(connector=connector, course__isnull=True).update(
        finished_at=timezone.now() - datetime.timedelta(days=2)
    )
    enqueue_due()
    enqueue_due()
    assert queued.count() == 1


@pytest.mark.django_db
def test_retention_keeps_users_in_site_groups_and_forget_removes_them(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Purge skips external users with site-group rows; forgetting one deletes the rows."""
    run_catalogue(connector, site, monkeypatch)
    track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    old = timezone.now() - datetime.timedelta(days=90)
    ExternalUser.objects.update(last_seen_at=old)
    call_command("engage_purge_expired", stdout=StringIO())
    assert ExternalUser.objects.count() == 3

    out = StringIO()
    call_command("engage_forget_lms_user", str(connector.id), "4", stdout=out)
    assert "site group membership" in out.getvalue()
    assert not SiteGroupMembership.objects.filter(external_user__external_user_id="4").exists()
    assert not ExternalUser.objects.filter(external_user_id="4").exists()


@pytest.mark.django_db
def test_connector_purge_removes_site_groups_and_archives_spaces(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Purging a connector removes its site groups and archives their spaces."""
    run_catalogue(connector, site, monkeypatch)
    login(connector, "4", "alice@example.edu")
    track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    space_pk = SiteGroup.objects.get(external_id="1").space_id
    call_command("engage_connector_purge", str(connector.id), stdout=StringIO())
    assert not SiteGroup.objects.exists()
    assert not ExternalUser.objects.exists()
    assert Organization.objects.get(pk=space_pk).status == Organization.Status.ARCHIVED


@pytest.mark.django_db
def test_course_sync_still_works_alongside_site_groups(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Course rosters and cohorts share ExternalUser rows without duplicates."""
    site.rosters["2"] = [teacher(3), student(4), student(5)]
    run_catalogue(connector, site, monkeypatch)
    track("1", connector)
    course = Course.objects.get(connector=connector, external_id="2")
    course.tracked = True
    course.save(update_fields=["tracked"])
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    assert sync_course(job).status == "succeeded"
    run_catalogue(connector, site, monkeypatch)
    assert ExternalUser.objects.filter(connector=connector).count() == 3


def _running_catalogue_job(connector: Connector) -> SyncJob:
    """Create a RUNNING catalogue job."""
    return SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )


@pytest.mark.django_db(transaction=True)
def test_postgres_concurrent_site_group_syncs_stay_consistent(
    connector: Connector, site: FakeMoodle, race: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two catalogue syncs and a course sync running together do not deadlock or duplicate rows."""
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    site.rosters["2"] = [teacher(3), student(4), student(5)]
    run_catalogue(connector, site, monkeypatch)
    users = [login(connector, str(i), f"u{i}@example.edu") for i in (3, 4, 5)]
    track("1", connector)
    course = Course.objects.get(connector=connector, external_id="2")
    course.tracked = True
    course.save(update_fields=["tracked"])

    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    catalogue_a = _running_catalogue_job(connector)
    catalogue_b = _running_catalogue_job(connector)
    course_job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    results: list[Any] = []

    def run(job: SyncJob) -> Any:
        def call() -> None:
            results.append(sync_course(job))

        return call

    outcomes = race(run(catalogue_a), run(catalogue_b), run(course_job))

    assert outcomes == [None, None, None]
    assert [r.status for r in results] == ["succeeded"] * 3, [r.error_code for r in results]
    assert SiteGroup.objects.filter(connector=connector).count() == 3
    assert SiteGroupMembership.objects.count() == 3
    space = SiteGroup.objects.get(external_id="1").space
    assert space is not None
    assert set(
        Membership.objects.filter(organization=space, state="active").values_list(
            "user_id", flat=True
        )
    ) == {u.pk for u in users}


@pytest.mark.django_db
def test_space_detail_exposes_the_cohort_name_only(connector: Connector) -> None:
    """A cohort space's detail names its cohort without LMS ids; clubs report null."""
    from rest_framework.test import APIClient

    from engage.organizations.services import ensure_space
    from test_api import auth_header_for_user

    group = SiteGroup.objects.create(
        connector=connector, external_id="77", name="Class of 2029", tracked=True
    )
    space = ensure_space(group)
    member = User.objects.create_user(email="cohort-member@example.edu")
    Membership.objects.create(
        organization=space,
        user=member,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    headers = auth_header_for_user(member)
    detail = APIClient().get(f"/api/v1/organizations/{space.slug}/", **headers).json()
    assert detail["site_group"] == {"id": str(group.pk), "name": "Class of 2029"}
    assert detail["course"] is None
    assert set(detail["site_group"]) == {"id", "name"}  # no LMS external id field


def test_scheduler_queues_the_first_catalogue_job_so_cohorts_can_be_listed(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh Moodle connector has no cohort rows, so nothing is tracked and nothing is queued
    unless the scheduler asks for the first listing itself."""
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    assert SiteGroup.objects.count() == 0
    enqueue_due()
    enqueue_due()  # a second pass does not stack a second job
    queued = SyncJob.objects.filter(
        connector=connector, course__isnull=True, program__isnull=True, status="queued"
    )
    assert queued.count() == 1


def test_worker_command_syncs_site_groups_for_a_catalogue_job(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """engage_sync must run the catalogue job through sync_course, not only discover courses.

    Regression: the command used to call discover_courses alone, so cohorts were never mirrored
    by the real worker even though sync_course (used directly in tests) did it.
    """
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )
    call_command("engage_sync", "--once", stdout=StringIO())
    job.refresh_from_db()
    assert job.status == SyncJob.Status.SUCCEEDED
    assert SiteGroup.objects.filter(connector=connector).count() == 3


def _catalogue_queue(connector: Connector) -> Any:
    """Return the queued catalogue jobs of a connector."""
    return SyncJob.objects.filter(
        connector=connector, course__isnull=True, program__isnull=True, status="queued"
    )


@pytest.mark.django_db
def test_site_without_cohorts_is_not_requeued_every_tick(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A succeeded catalogue job holds the next one back for a sync interval (review 1a)."""
    site.cohorts = []
    site.cohort_members = {}
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    for _ in range(3):
        enqueue_due()
        _catalogue_queue(connector).delete()
        assert run_catalogue(connector, site, monkeypatch).status == "succeeded"
    enqueue_due()
    assert _catalogue_queue(connector).count() == 0
    # After a full interval the listing is refreshed again.
    SyncJob.objects.filter(connector=connector).update(
        finished_at=timezone.now() - connector.sync_interval - datetime.timedelta(minutes=1)
    )
    enqueue_due()
    assert _catalogue_queue(connector).count() == 1


@pytest.mark.django_db
def test_tracked_group_is_not_requeued_between_interval_and_last_seen_refresh(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A group synced 8 h ago (interval 6 h, last-seen refresh 24 h) is not due every tick."""
    run_catalogue(connector, site, monkeypatch)
    track("1", connector)
    run_catalogue(connector, site, monkeypatch)
    eight_hours = timezone.now() - datetime.timedelta(hours=8)
    SyncJob.objects.filter(connector=connector).update(finished_at=eight_hours)
    enqueue_due()
    first = _catalogue_queue(connector).count()
    _catalogue_queue(connector).delete()
    run_catalogue(connector, site, monkeypatch)
    enqueue_due()
    assert first == 1
    assert _catalogue_queue(connector).count() == 0


@pytest.mark.django_db
def test_running_catalogue_job_blocks_a_second(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A RUNNING catalogue job suppresses scheduling, not only a QUEUED one."""
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    enqueue_due()
    assert _catalogue_queue(connector).count() == 0


@pytest.mark.django_db
def test_catalogue_failure_is_recorded_and_not_leaked_as_running(
    connector: Connector, site: FakeMoodle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected token fails the worker's catalogue job with a code instead of escaping."""
    site.error = {"exception": "moodle_exception", "errorcode": "invalidtoken", "message": "x"}
    adapter = make_adapter(connector, site)
    monkeypatch.setattr("engage.connectors.services.get_adapter", lambda conn: adapter)
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.QUEUED,
        not_before=timezone.now(),
    )
    call_command("engage_sync", "--once", stdout=StringIO())
    job.refresh_from_db()
    assert job.status != SyncJob.Status.RUNNING
    assert job.error_code == "auth_failed"
    n = SyncJob.objects.count()
    enqueue_due()  # the retried or failed job keeps the scheduler from stacking another
    assert SyncJob.objects.count() == n
