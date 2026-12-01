"""Tests for club and course space announcements: posting, editing, removal, visibility, the daily
limit, the background fan-out, and the personal data registry."""

from __future__ import annotations

import datetime
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser
from engage.connectors.services import reconcile_spaces
from engage.identity.models import LoginProvider
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import (
    claim_next_outbound_email,
    process_next_outbound_email,
    set_channel_preference,
)
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    ANNOUNCEMENT_DAILY_LIMIT,
    ANNOUNCEMENT_FANOUT_JOB,
    announcement_can_remove,
    create_membership_for_staff,
    create_organization,
    deliver_announcement_fanout,
    edit_announcement,
    leave_membership,
    post_announcement,
    remove_announcement,
    remove_officer_role,
    visible_announcements_for,
)


@pytest.fixture
def login_provider(db: None, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Login provider that the Open edX connector uses."""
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
    """Open edX connector that creates course spaces and reconciles teaching staff."""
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
    """A tracked course whose space the connector reconciles."""
    return Course.objects.create(
        connector=connector,
        external_id="course-v1:Campus+CS101+2026_T1",
        title="Intro to CS",
        short_code="CS101",
        tracked=True,
    )


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user."""
    return User.objects.create_user(email="c6-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club."""
    return create_organization(staff, slug="c6-club", name="C6 Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """An active officer of the club, who is also the usual author."""
    user = User.objects.create_user(email="c6-officer@example.edu")
    create_membership_for_staff(
        staff, club, user, role=Membership.Role.OFFICER, officer_title="President"
    )
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """An active ordinary member of the club."""
    user = User.objects.create_user(email="c6-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


def _post(
    actor: User,
    organization: Organization,
    *,
    title: str = "Welcome back",
    body: str = "Meeting moved to Room 4.",
    audience: str = Announcement.Audience.ALL_MEMBERS,
) -> Announcement:
    """Post an announcement with default text."""
    return post_announcement(actor, organization, title=title, body=body, audience=audience)


def _inbox(user: User) -> list[Notification]:
    """Return the user's announcement inbox rows."""
    return list(Notification.objects.filter(user=user, kind=NotificationKind.ANNOUNCEMENT))


# ---------------------------------------------------------------------------
# Posting and permissions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_member_cannot_post(member: User, club: Organization) -> None:
    with pytest.raises(PermissionDenied):
        _post(member, club)
    assert not Announcement.objects.exists()


@pytest.mark.django_db
def test_officer_and_staff_can_post_and_the_post_is_audited_and_queued(
    officer: User, staff: User, club: Organization
) -> None:
    by_officer = _post(officer, club)
    by_staff = _post(staff, club, title="From staff")

    assert by_officer.author_id == officer.pk
    assert by_staff.author_id == staff.pk
    assert AuditEvent.objects.filter(
        action="announcement.posted", object_id=str(by_officer.pk), organization=club
    ).exists()
    assert (
        Job.objects.filter(
            kind=ANNOUNCEMENT_FANOUT_JOB, dedupe_key=f"announcement:{by_officer.pk}"
        ).count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize(("manage_spaces", "may_post"), [(True, True), (False, False)])
def test_course_staff_post_only_when_course_staff_manage_spaces_is_on(
    connector: Connector, course: Course, manage_spaces: bool, may_post: bool
) -> None:
    connector.course_staff_manage_spaces = manage_spaces
    connector.save(update_fields=["course_staff_manage_spaces"])
    teacher = User.objects.create_user(email=f"teacher-{manage_spaces}@example.edu")
    external = ExternalUser.objects.create(
        connector=connector, external_user_id=f"t-{manage_spaces}", user=teacher
    )
    Enrollment.objects.create(
        course=course,
        external_user=external,
        role=Enrollment.Role.TEACHING_STAFF,
        is_active=True,
    )
    reconcile_spaces(course)
    course.refresh_from_db()
    space = course.space
    assert space is not None

    if may_post:
        assert _post(teacher, space).organization_id == space.pk
    else:
        with pytest.raises(PermissionDenied):
            _post(teacher, space)
        assert not Announcement.objects.filter(organization=space).exists()


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_only_the_author_can_edit_and_the_edit_is_recorded(
    officer: User, staff: User, club: Organization
) -> None:
    announcement = _post(officer, club)

    edited = edit_announcement(officer, announcement, title="Welcome back, everyone")

    assert edited.title == "Welcome back, everyone"
    assert edited.edited_at is not None
    assert AuditEvent.objects.filter(
        action="announcement.edited", object_id=str(edited.pk)
    ).exists()
    with pytest.raises(PermissionDenied):
        edit_announcement(staff, announcement, title="Not theirs")


@pytest.mark.django_db
def test_edit_is_refused_after_the_24_hour_window(officer: User, club: Organization) -> None:
    announcement = _post(officer, club)
    Announcement.objects.filter(pk=announcement.pk).update(
        published_at=timezone.now() - timedelta(hours=25)
    )
    announcement.refresh_from_db()

    with pytest.raises(ValidationError, match="within 24 hours"):
        edit_announcement(officer, announcement, title="Too late")


@pytest.mark.django_db
def test_former_officer_who_wrote_a_post_can_no_longer_edit_it(
    officer: User, staff: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    remove_officer_role(staff, Membership.objects.get(organization=club, user=officer))

    with pytest.raises(PermissionDenied):
        edit_announcement(officer, announcement, title="Still mine?")


# ---------------------------------------------------------------------------
# Removal
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_removal_is_limited_to_staff_officers_and_the_author(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    assert not announcement_can_remove(member, announcement)
    with pytest.raises(PermissionDenied):
        remove_announcement(member, announcement)

    removed = remove_announcement(staff, announcement)

    assert removed.removed_at is not None
    assert removed.removed_by_id == staff.pk
    assert AuditEvent.objects.filter(
        action="announcement.removed", object_id=str(removed.pk)
    ).exists()
    assert remove_announcement(officer, removed).removed_at == removed.removed_at


@pytest.mark.django_db
def test_author_can_remove_their_own_post_without_being_an_officer(
    staff: User, club: Organization
) -> None:
    former = User.objects.create_user(email="c6-former@example.edu")
    create_membership_for_staff(staff, club, former, role=Membership.Role.OFFICER)
    announcement = _post(former, club)
    remove_officer_role(staff, Membership.objects.get(organization=club, user=former))

    assert remove_announcement(former, announcement).removed_at is not None


# ---------------------------------------------------------------------------
# Visibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_members_see_all_members_posts_and_managers_see_everything(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    open_post = _post(officer, club, title="Open")
    officers_post = _post(officer, club, title="Officers", audience=Announcement.Audience.OFFICERS)
    removed = _post(officer, club, title="Gone")
    remove_announcement(staff, removed)
    outsider = User.objects.create_user(email="c6-outsider@example.edu")
    pending = User.objects.create_user(email="c6-pending@example.edu")
    create_membership_for_staff(staff, club, pending, state=Membership.State.PENDING)

    assert set(visible_announcements_for(member, club)) == {open_post}
    assert set(visible_announcements_for(officer, club)) == {open_post, officers_post}
    assert set(visible_announcements_for(staff, club)) == {open_post, officers_post}
    assert not visible_announcements_for(outsider, club).exists()
    assert not visible_announcements_for(pending, club).exists()


@pytest.mark.django_db
def test_a_member_who_left_no_longer_sees_the_feed(
    officer: User, member: User, club: Organization
) -> None:
    _post(officer, club)
    leave_membership(member, Membership.objects.get(organization=club, user=member))

    assert not visible_announcements_for(member, club).exists()


# ---------------------------------------------------------------------------
# Daily limit
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_daily_limit_is_five_posts_per_rolling_24_hours(
    officer: User, staff: User, club: Organization
) -> None:
    for index in range(ANNOUNCEMENT_DAILY_LIMIT):
        _post(officer, club, title=f"Update {index}")

    with pytest.raises(ValidationError, match=f"{ANNOUNCEMENT_DAILY_LIMIT} updates"):
        _post(officer, club, title="One too many")

    other = create_organization(staff, slug="c6-other", name="Other club")
    other_officer = User.objects.create_user(email="c6-other-officer@example.edu")
    create_membership_for_staff(staff, other, other_officer, role=Membership.Role.OFFICER)
    assert _post(other_officer, other).organization_id == other.pk

    Announcement.objects.filter(organization=club).update(
        published_at=timezone.now() - timedelta(hours=25)
    )
    assert _post(officer, club, title="After the window").title == "After the window"


@pytest.mark.django_db
def test_removed_posts_still_count_toward_the_daily_limit(
    officer: User, staff: User, club: Organization
) -> None:
    posts = [
        _post(officer, club, title=f"Update {index}") for index in range(ANNOUNCEMENT_DAILY_LIMIT)
    ]
    remove_announcement(staff, posts[0])

    with pytest.raises(ValidationError):
        _post(officer, club, title="Post after a removal")


# ---------------------------------------------------------------------------
# Background fan-out
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_fanout_reaches_active_members_not_the_author_or_pending_users(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    pending = User.objects.create_user(email="c6-waiting@example.edu")
    create_membership_for_staff(staff, club, pending, state=Membership.State.PENDING)
    announcement = _post(officer, club)
    assert _inbox(member) == []

    assert run_pending_jobs() == 1

    [row] = _inbox(member)
    assert row.title == "New update from C6 Club: Welcome back"
    assert row.url == f"/clubs/{club.slug}"
    assert row.organization_id == club.pk
    assert row.announcement_id == announcement.pk
    assert _inbox(officer) == []
    assert _inbox(pending) == []


@pytest.mark.django_db
def test_officers_audience_reaches_only_officers(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    _post(staff, club, audience=Announcement.Audience.OFFICERS)

    run_pending_jobs()

    assert len(_inbox(officer)) == 1
    assert _inbox(member) == []


@pytest.mark.django_db
def test_fanout_honours_each_members_channel_preferences(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    quiet = User.objects.create_user(email="c6-quiet@example.edu")
    create_membership_for_staff(staff, club, quiet)
    set_channel_preference(member, NotificationKind.ANNOUNCEMENT, in_app=False)
    set_channel_preference(quiet, NotificationKind.ANNOUNCEMENT, email=False)

    _post(officer, club)
    run_pending_jobs()

    assert _inbox(member) == []
    assert (
        OutboundEmail.objects.filter(user=member, kind=NotificationKind.ANNOUNCEMENT).count() == 1
    )
    assert len(_inbox(quiet)) == 1
    assert not OutboundEmail.objects.filter(user=quiet, kind=NotificationKind.ANNOUNCEMENT).exists()


@pytest.mark.django_db
def test_membership_is_read_when_the_job_runs(
    officer: User, member: User, club: Organization
) -> None:
    _post(officer, club)
    leave_membership(member, Membership.objects.get(organization=club, user=member))

    run_pending_jobs()

    assert _inbox(member) == []


@pytest.mark.django_db
def test_closed_accounts_get_nothing(officer: User, member: User, club: Organization) -> None:
    member.is_active = False
    member.save(update_fields=["is_active"])
    _post(officer, club)

    run_pending_jobs()

    assert _inbox(member) == []


@pytest.mark.django_db
def test_removal_before_the_job_runs_sends_nothing(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    remove_announcement(staff, announcement)

    run_pending_jobs()

    assert _inbox(member) == []
    assert not OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT).exists()


@pytest.mark.django_db
def test_removal_deletes_the_inbox_rows_and_edits_refresh_them(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    assert len(_inbox(member)) == 1

    edit_announcement(officer, announcement, title="Room changed")
    [row] = _inbox(member)
    assert row.title == "New update from C6 Club: Room changed"

    remove_announcement(staff, announcement)
    assert _inbox(member) == []


@pytest.mark.django_db
def test_rerunning_the_fanout_writes_one_inbox_row_and_one_email_per_member(
    officer: User, member: User, club: Organization
) -> None:
    """Hung-job recovery re-runs a RUNNING job, so the handler must be safe to run twice."""
    announcement = _post(officer, club)
    payload = {"announcement_id": str(announcement.pk)}

    deliver_announcement_fanout(payload)
    deliver_announcement_fanout(payload)

    assert len(_inbox(member)) == 1
    assert (
        OutboundEmail.objects.filter(user=member, kind=NotificationKind.ANNOUNCEMENT).count() == 1
    )


@pytest.mark.django_db
def test_a_line_break_in_the_title_is_collapsed_and_the_email_still_sends(
    officer: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club, title="Room\r\nchanged")
    assert announcement.title == "Room changed"
    run_pending_jobs()

    email = process_next_outbound_email("test-worker")

    assert email is not None
    assert email.subject == "C6 Club: Room changed"
    assert email.status == OutboundEmail.Status.SENT


@pytest.mark.django_db
def test_removal_deletes_queued_emails_and_keeps_the_ones_already_sent(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    second = User.objects.create_user(email="c6-second@example.edu")
    create_membership_for_staff(staff, club, second)
    announcement = _post(officer, club)
    run_pending_jobs()
    first = process_next_outbound_email("test-worker")
    assert first is not None
    assert first.status == OutboundEmail.Status.SENT

    remove_announcement(staff, announcement)

    statuses = list(
        OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT).values_list(
            "status", flat=True
        )
    )
    assert statuses == [OutboundEmail.Status.SENT]


@pytest.mark.django_db
def test_edit_rewrites_queued_emails_and_leaves_sent_ones_alone(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    second = User.objects.create_user(email="c6-edit-second@example.edu")
    create_membership_for_staff(staff, club, second)
    announcement = _post(officer, club)
    run_pending_jobs()
    process_next_outbound_email("test-worker")

    edit_announcement(officer, announcement, title="Room changed", body="Meeting moved to Room 9.")

    by_status = {
        row.status: row for row in OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT)
    }
    assert by_status[OutboundEmail.Status.SENT].subject == "C6 Club: Welcome back"
    assert by_status[OutboundEmail.Status.SENT].text == "Meeting moved to Room 4."
    assert by_status[OutboundEmail.Status.QUEUED].subject == "C6 Club: Room changed"
    assert by_status[OutboundEmail.Status.QUEUED].text == "Meeting moved to Room 9."


@pytest.mark.django_db
def test_fanout_covers_every_recipient_across_batches(
    monkeypatch: pytest.MonkeyPatch, officer: User, staff: User, club: Organization
) -> None:
    monkeypatch.setattr("engage.notifications.services.NOTIFY_BATCH_SIZE", 2)
    members = []
    for index in range(5):
        user = User.objects.create_user(email=f"c6-batch-{index}@example.edu")
        create_membership_for_staff(staff, club, user)
        members.append(user)
    _post(officer, club)

    run_pending_jobs()

    assert all(len(_inbox(user)) == 1 for user in members)


@pytest.mark.django_db
def test_fanout_handler_ignores_unknown_and_archived_announcements(
    officer: User, club: Organization
) -> None:
    deliver_announcement_fanout({"announcement_id": "00000000-0000-0000-0000-000000000000"})
    announcement = _post(officer, club)
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)

    deliver_announcement_fanout({"announcement_id": str(announcement.pk)})

    assert not Notification.objects.filter(announcement=announcement).exists()


# ---------------------------------------------------------------------------
# PostgreSQL row-lock races
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_concurrent_posts_cannot_exceed_the_daily_limit(
    officer: User, club: Organization, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    for index in range(ANNOUNCEMENT_DAILY_LIMIT - 1):
        _post(officer, club, title=f"Seed {index}")

    outcomes = race(
        partial(_post, officer, club, title="Race A"),
        partial(_post, officer, club, title="Race B"),
    )

    assert sorted(type(o).__name__ for o in outcomes) == ["NoneType", "ValidationError"]
    assert Announcement.objects.filter(organization=club).count() == ANNOUNCEMENT_DAILY_LIMIT


@pytest.mark.django_db(transaction=True)
def test_removal_racing_the_fanout_leaves_no_inbox_rows(
    officer: User, staff: User, member: User, club: Organization, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    announcement = _post(officer, club)

    outcomes = race(
        partial(deliver_announcement_fanout, {"announcement_id": str(announcement.pk)}),
        partial(remove_announcement, staff, announcement),
    )

    assert all(outcome is None for outcome in outcomes), outcomes
    assert not Notification.objects.filter(announcement=announcement).exists()


@pytest.mark.django_db(transaction=True)
def test_removal_racing_a_worker_claim_leaves_no_queued_email(
    officer: User, staff: User, member: User, club: Organization, race: Any
) -> None:
    """A worker claim racing the removal either gets an email, which then stays, or finds none."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    second = User.objects.create_user(email="c6-race-second@example.edu")
    create_membership_for_staff(staff, club, second)
    announcement = _post(officer, club)
    run_pending_jobs()
    claimed: list[OutboundEmail | None] = []

    outcomes = race(
        partial(remove_announcement, staff, announcement),
        lambda: claimed.append(claim_next_outbound_email("race-worker")),
    )

    assert all(outcome is None for outcome in outcomes), outcomes
    assert not OutboundEmail.objects.filter(
        kind=NotificationKind.ANNOUNCEMENT, status=OutboundEmail.Status.QUEUED
    ).exists()
    for email in claimed:
        if email is not None:
            assert OutboundEmail.objects.filter(pk=email.pk).exists()


# ---------------------------------------------------------------------------
# Personal data
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_export_lists_authored_posts_and_erasure_keeps_the_post_without_its_author(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club, title="Mine")
    removed = _post(officer, club, title="Taken down")
    remove_announcement(staff, removed)
    run_pending_jobs()

    exported = export_user_data(officer)
    assert [row["title"] for row in exported["announcements"]] == ["Mine", "Taken down"]
    assert exported["announcements"][0]["body"] == announcement.body
    assert export_user_data(staff)["acted_references"]["announcements_removed"] == [str(removed.pk)]

    erase_user(officer, reason="gdpr_transient")

    announcement.refresh_from_db()
    assert announcement.author_id is None
    assert announcement.title == "Mine"
    assert visible_announcements_for(member, club).get().pk == announcement.pk
