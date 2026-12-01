"""Tests for content reports: filing and visibility, auto-hide, the staff queue, resolution,
reporter notices, audit, and the personal data registry.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.context import reset_audit_context, set_audit_context
from engage.audit.models import AuditEvent
from engage.events.models import Event
from engage.events.services import create_event, publish_event, register_for_event
from engage.jobs.services import run_pending_jobs
from engage.moderation.models import ContentReport
from engage.moderation.services import (
    AUTO_HIDE_REPORT_THRESHOLD,
    open_report_queue,
    report_content,
    resolve_content_reports,
)
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import inbox_rows_for
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    leave_membership,
    post_announcement,
    remove_announcement,
    visible_announcements_for,
)

Action = ContentReport.ResolveAction
Reason = ContentReport.Reason
TargetType = ContentReport.TargetType


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff. The display name is checked so it can never leak into a reporter's notice."""
    return User.objects.create_user(
        email="mod-staff@example.edu",
        display_name="Dean Smith Reviewer",
        is_staff=True,
    )


@pytest.fixture
def club(staff: User) -> Organization:
    """A listed club."""
    return create_organization(staff, slug="mod-club", name="Moderation Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """A club officer who posts updates."""
    user = User.objects.create_user(email="mod-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def members(staff: User, club: Organization) -> list[User]:
    """Four ordinary members, enough to reach the auto-hide threshold with distinct reporters."""
    people = []
    for index in range(4):
        user = User.objects.create_user(email=f"mod-member-{index}@example.edu")
        create_membership_for_staff(staff, club, user)
        people.append(user)
    return people


@pytest.fixture
def outsider(db: None) -> User:
    """A signed-in student who belongs to no club."""
    return User.objects.create_user(email="mod-outsider@example.edu")


def _update(officer: User, club: Organization, title: str = "Rover day") -> Announcement:
    """Post an all-members update."""
    return post_announcement(officer, club, title=title, body="Bring boots.")


def _event(officer: User, club: Organization, *, audience: str | None = None) -> Event:
    """Create and publish an event for the club."""
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        officer,
        club,
        title="Robot showcase",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=audience,
    )
    return publish_event(officer, event)


def _report_update(
    reporters: list[User], announcement: Announcement, *, reason: str = Reason.SPAM
) -> list[ContentReport]:
    """File one report per reporter on an update."""
    return [
        report_content(
            reporter,
            TargetType.ANNOUNCEMENT,
            announcement.pk,
            reason=reason,
            details=f"Spam from {reporter.pk}",
        )
        for reporter in reporters
    ]


def _inbox(user: User) -> list[Notification]:
    """Return a user's report-outcome notices."""
    return list(Notification.objects.filter(user=user, kind=NotificationKind.REPORT_OUTCOME))


# ---------------------------------------------------------------------------
# Filing and visibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_member_reports_an_update_and_the_details_are_trimmed(
    officer: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)

    report = report_content(
        members[0],
        TargetType.ANNOUNCEMENT,
        announcement.pk,
        reason=Reason.HARASSMENT,
        details="  Name-calling in the body.  ",
    )

    assert report.status == ContentReport.Status.OPEN
    assert report.reporter_id == members[0].pk
    assert report.details == "Name-calling in the body."
    assert report.handled_by_id is None


@pytest.mark.django_db
def test_items_the_reporter_cannot_see_raise_the_same_404_as_missing_ones(
    officer: User, club: Organization, outsider: User
) -> None:
    announcement = _update(officer, club)
    missing = uuid.uuid4()

    with pytest.raises(Http404) as hidden_error:
        report_content(outsider, TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.SPAM)
    with pytest.raises(Http404) as missing_error:
        report_content(outsider, TargetType.ANNOUNCEMENT, missing, reason=Reason.SPAM)

    assert str(hidden_error.value) == str(missing_error.value)
    assert not ContentReport.objects.exists()


@pytest.mark.django_db
def test_members_only_events_and_drafts_are_404_for_non_members(
    officer: User, club: Organization, members: list[User], outsider: User
) -> None:
    members_only = _event(officer, club, audience=Event.Audience.MEMBER)
    with pytest.raises(Http404):
        report_content(outsider, TargetType.EVENT, members_only.pk, reason=Reason.OTHER)
    report_content(members[0], TargetType.EVENT, members_only.pk, reason=Reason.OTHER)

    draft_start = timezone.now() + timedelta(days=5)
    draft = create_event(
        officer,
        club,
        title="Draft only",
        starts_at=draft_start,
        ends_at=draft_start + timedelta(hours=1),
    )
    with pytest.raises(Http404):
        report_content(members[0], TargetType.EVENT, draft.pk, reason=Reason.OTHER)


@pytest.mark.django_db
def test_unlisted_clubs_are_404_for_outsiders(
    staff: User, club: Organization, outsider: User
) -> None:
    club.visibility = Organization.Visibility.UNLISTED
    club.save(update_fields=["visibility"])

    with pytest.raises(Http404):
        report_content(outsider, TargetType.ORGANIZATION, club.pk, reason=Reason.SPAM)


@pytest.mark.django_db
def test_a_second_open_report_on_the_same_item_is_refused_and_a_dismissed_one_is_not_a_block(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    first = report_content(members[0], TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.SPAM)

    with pytest.raises(ValidationError, match="already reported"):
        report_content(members[0], TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.OTHER)

    resolve_content_reports(staff, first, action=Action.DISMISS)
    again = report_content(
        members[0], TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.OTHER
    )
    assert again.status == ContentReport.Status.OPEN


@pytest.mark.django_db
def test_bad_type_reason_or_details_are_refused(
    officer: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)

    with pytest.raises(ValidationError):
        report_content(members[0], "vote", announcement.pk, reason=Reason.SPAM)
    with pytest.raises(ValidationError):
        report_content(members[0], TargetType.ANNOUNCEMENT, announcement.pk, reason="rude")
    with pytest.raises(ValidationError, match="1000"):
        report_content(
            members[0],
            TargetType.ANNOUNCEMENT,
            announcement.pk,
            reason=Reason.SPAM,
            details="x" * 1001,
        )


# ---------------------------------------------------------------------------
# Auto-hide
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_third_distinct_report_hides_the_update_from_members_and_their_inboxes(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    run_pending_jobs()
    assert Notification.objects.filter(user=members[3], announcement=announcement).exists()

    _report_update(members[:2], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is None

    _report_update(members[2:3], announcement)
    announcement.refresh_from_db()

    assert AUTO_HIDE_REPORT_THRESHOLD == 3
    assert announcement.hidden_pending_review_at is not None
    # The rows stay, but the member inbox does not list them while the update is hidden.
    assert Notification.objects.filter(user=members[3], announcement=announcement).exists()
    assert not inbox_rows_for(members[3]).filter(announcement=announcement).exists()
    assert list(visible_announcements_for(members[0], club)) == []
    assert [post.pk for post in visible_announcements_for(officer, club)] == [announcement.pk]
    assert [post.pk for post in visible_announcements_for(staff, club)] == [announcement.pk]
    audit = AuditEvent.objects.get(
        action="announcement.hidden_pending_review", object_id=str(announcement.pk)
    )
    assert audit.changes == {"open_reports": 3}


@pytest.mark.django_db
def test_the_auto_hide_audit_event_has_no_request_context_of_the_reporter(
    officer: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    _report_update(members[:2], announcement)

    # The third report arrives on a request. The hide is the system's action, not that reporter's.
    token = set_audit_context("request-of-third-reporter", "203.0.113.9")
    try:
        _report_update(members[2:3], announcement)
    finally:
        reset_audit_context(token)

    audit = AuditEvent.objects.get(
        action="announcement.hidden_pending_review", object_id=str(announcement.pk)
    )
    assert audit.request_id == ""
    assert audit.ip_hash == ""
    assert audit.actor is None
    assert audit.actor_kind == AuditEvent.ActorKind.SYSTEM


@pytest.mark.django_db
def test_events_and_clubs_are_never_hidden_by_reports(
    officer: User, club: Organization, members: list[User]
) -> None:
    event = _event(officer, club)
    for reporter in members:
        report_content(reporter, TargetType.EVENT, event.pk, reason=Reason.SPAM)
        report_content(reporter, TargetType.ORGANIZATION, club.pk, reason=Reason.SPAM)

    event.refresh_from_db()
    club.refresh_from_db()
    assert event.status == Event.Status.PUBLISHED
    assert club.status == Organization.Status.ACTIVE
    assert ContentReport.objects.filter(status=ContentReport.Status.OPEN).count() == 8


@pytest.mark.django_db
def test_a_reporter_whose_report_was_dismissed_cannot_hide_the_update_again(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:3], announcement)
    resolve_content_reports(staff, reports[-1], action=Action.DISMISS)
    assert Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at is None

    # The same three reporters file again. Their new reports stay open for staff, but they do not
    # hide the update a second time.
    again = _report_update(members[:3], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is None
    assert (
        ContentReport.objects.filter(
            pk__in=[report.pk for report in again], status=ContentReport.Status.OPEN
        ).count()
        == 3
    )

    # Three members who have not reported before still hide it.
    fresh = []
    for index in range(3):
        user = User.objects.create_user(email=f"mod-fresh-{index}@example.edu")
        create_membership_for_staff(staff, club, user)
        fresh.append(user)
    _report_update(fresh[:2], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is None
    _report_update(fresh[2:], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is not None


@pytest.mark.django_db
def test_reports_from_members_who_have_left_the_club_do_not_count_toward_a_hide(
    officer: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    _report_update(members[:2], announcement)
    leaver = Membership.objects.get(organization=club, user=members[0])
    leave_membership(members[0], leaver)

    # The leaver's open report no longer counts, so the third report is not enough on its own.
    _report_update(members[2:3], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is None

    _report_update(members[3:4], announcement)
    announcement.refresh_from_db()
    assert announcement.hidden_pending_review_at is not None


@pytest.mark.django_db
def test_dismissing_restores_a_hidden_update_and_members_get_it_again(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:3], announcement)
    assert Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at is not None

    resolved = resolve_content_reports(staff, reports[-1], action=Action.DISMISS, note="Not spam.")

    assert resolved == 3
    assert Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at is None
    assert list(visible_announcements_for(members[0], club)) == [
        Announcement.objects.get(pk=announcement.pk)
    ]
    run_pending_jobs()
    assert Notification.objects.filter(user=members[3], announcement=announcement).count() == 1
    outcome = _inbox(members[0])
    assert len(outcome) == 1
    assert (
        outcome[0].body == "Campus staff reviewed the update you reported, and it is visible again."
    )


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_dismissing_reports_on_an_update_removed_while_hidden_does_not_restore_it(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:3], announcement)
    remove_announcement(staff, announcement)

    resolve_content_reports(staff, reports[-1], action=Action.DISMISS)

    announcement.refresh_from_db()
    assert announcement.removed_at is not None
    assert not AuditEvent.objects.filter(
        action="announcement.restored", object_id=str(announcement.pk)
    ).exists()
    [notice] = _inbox(members[0])
    assert notice.body == "Campus staff reviewed the update you reported and took no action."


@pytest.mark.django_db
def test_removing_an_update_removes_it_for_everyone_and_tells_each_reporter(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:2], announcement)

    resolve_content_reports(staff, reports[-1], action=Action.REMOVE_CONTENT)

    announcement.refresh_from_db()
    assert announcement.removed_at is not None
    assert list(visible_announcements_for(officer, club)) == []
    for reporter in members[:2]:
        [notice] = _inbox(reporter)
        assert notice.body == "Campus staff reviewed the update you reported and removed it."
    assert (
        ContentReport.objects.filter(
            status=ContentReport.Status.ACTIONED,
            handled_by=staff,
        ).count()
        == 2
    )


@pytest.mark.django_db
def test_removing_an_event_cancels_it_and_its_registrants_hear_about_it(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    event = _event(officer, club)
    register_for_event(event, members[3])
    reports = [report_content(members[0], TargetType.EVENT, event.pk, reason=Reason.INAPPROPRIATE)]

    resolve_content_reports(staff, reports[0], action=Action.REMOVE_CONTENT)

    event.refresh_from_db()
    assert event.status == Event.Status.CANCELLED
    assert Notification.objects.filter(
        user=members[3], kind=NotificationKind.EVENT_CANCELLED
    ).exists()
    [notice] = _inbox(members[0])
    assert notice.body == "Campus staff reviewed the event you reported and cancelled it."


@pytest.mark.django_db
def test_a_club_is_never_removed_from_the_queue_and_actioned_needs_a_note(
    staff: User, club: Organization, members: list[User]
) -> None:
    reports = [
        report_content(member, TargetType.ORGANIZATION, club.pk, reason=Reason.HARASSMENT)
        for member in members[:2]
    ]

    with pytest.raises(ValidationError, match="Edit or archive"):
        resolve_content_reports(staff, reports[-1], action=Action.REMOVE_CONTENT)
    with pytest.raises(ValidationError, match="Say what you did"):
        resolve_content_reports(staff, reports[-1], action=Action.ACTIONED, note="   ")

    resolved = resolve_content_reports(
        staff, reports[-1], action=Action.ACTIONED, note="Renamed the club in admin."
    )

    club.refresh_from_db()
    assert resolved == 2
    assert club.status == Organization.Status.ACTIVE
    actioned = ContentReport.objects.filter(status=ContentReport.Status.ACTIONED)
    assert actioned.count() == 2
    assert set(actioned.values_list("outcome_note", flat=True)) == {"Renamed the club in admin."}
    assert _inbox(members[0])[0].body == (
        "Campus staff reviewed the club you reported and took action."
    )


@pytest.mark.django_db
def test_actioned_is_only_for_clubs(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)

    with pytest.raises(ValidationError, match="Dismiss the reports or remove"):
        resolve_content_reports(staff, report, action=Action.ACTIONED, note="Done.")


@pytest.mark.django_db
def test_one_resolution_closes_every_open_report_on_the_item(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:3], announcement)

    resolved = resolve_content_reports(staff, reports[-1], action=Action.DISMISS, note="Fine.")

    assert resolved == 3
    closed = ContentReport.objects.filter(target_id=announcement.pk)
    assert {row.status for row in closed} == {ContentReport.Status.DISMISSED}
    assert {row.handled_by_id for row in closed} == {staff.pk}
    assert all(row.handled_at is not None for row in closed)
    assert {row.outcome_note for row in closed} == {"Fine."}


@pytest.mark.django_db
def test_a_handled_report_cannot_be_resolved_again(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)
    resolve_content_reports(staff, report, action=Action.DISMISS)

    with pytest.raises(ValidationError, match="already handled"):
        resolve_content_reports(staff, report, action=Action.DISMISS)


@pytest.mark.django_db
def test_a_stale_queue_row_cannot_close_reports_staff_never_saw(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    first = _report_update(members[:1], announcement)[0]
    # A report arrives after staff loaded the queue, so the row's report is no longer the newest.
    newest = _report_update(members[1:2], announcement)[0]

    with pytest.raises(ValidationError, match="New reports arrived. Reload the queue."):
        resolve_content_reports(staff, first, action=Action.DISMISS)
    assert ContentReport.objects.filter(status=ContentReport.Status.OPEN).count() == 2

    # Resolving from the newest report closes both. A row that still points at a handled report
    # is refused while a newer report is open.
    resolve_content_reports(staff, newest, action=Action.DISMISS)
    late = _report_update(members[2:3], announcement)[0]
    with pytest.raises(ValidationError, match="New reports arrived. Reload the queue."):
        resolve_content_reports(staff, newest, action=Action.DISMISS)
    assert ContentReport.objects.get(pk=late.pk).status == ContentReport.Status.OPEN


@pytest.mark.django_db
def test_only_campus_staff_read_the_queue_or_resolve(
    officer: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)

    with pytest.raises(PermissionDenied):
        open_report_queue(members[0])
    with pytest.raises(PermissionDenied):
        resolve_content_reports(officer, report, action=Action.DISMISS)
    assert ContentReport.objects.get(pk=report.pk).status == ContentReport.Status.OPEN


@pytest.mark.django_db
def test_every_resolution_is_audited_with_its_action_count_and_target_but_not_the_note(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    reports = _report_update(members[:2], announcement)

    resolve_content_reports(staff, reports[-1], action=Action.DISMISS, note="Checked it.")

    audit = AuditEvent.objects.get(action="content_report.resolved", object_id=str(announcement.pk))
    assert audit.actor_id == staff.pk
    # The note stays in ContentReport.outcome_note. The club's officers can read this trail.
    assert audit.changes == {
        "action": "dismiss",
        "target_type": "announcement",
        "target_id": str(announcement.pk),
        "reports": 2,
    }


@pytest.mark.django_db
def test_reporters_are_told_the_outcome_without_the_staff_name_or_note(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)

    resolve_content_reports(staff, report, action=Action.DISMISS, note="Internal: check the link.")

    [notice] = _inbox(members[0])
    assert notice.title == "Update on your report"
    assert notice.body == "Campus staff reviewed the update you reported and took no action."
    assert notice.url == f"/clubs/{club.slug}"
    email = OutboundEmail.objects.get(user=members[0], kind=NotificationKind.REPORT_OUTCOME)
    for text in (notice.body, notice.title, email.subject, email.text):
        assert "Dean" not in text
        assert "Internal" not in text
        assert staff.email not in text


@pytest.mark.django_db
def test_an_erased_reporter_is_not_notified(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)
    erase_user(members[0], requested_by=staff)

    resolve_content_reports(staff, report, action=Action.DISMISS)

    assert not Notification.objects.filter(kind=NotificationKind.REPORT_OUTCOME).exists()


# ---------------------------------------------------------------------------
# Staff queue
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_queue_groups_open_reports_by_item_with_reason_counts_and_newest_details(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    event = _event(officer, club)
    report_content(members[0], TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.SPAM)
    report_content(members[1], TargetType.ANNOUNCEMENT, announcement.pk, reason=Reason.SPAM)
    newest = report_content(
        members[2],
        TargetType.ANNOUNCEMENT,
        announcement.pk,
        reason=Reason.HARASSMENT,
        details="Newest details",
    )
    report_content(members[3], TargetType.EVENT, event.pk, reason=Reason.OTHER)

    queue = {(item["target_type"], item["target_id"]): item for item in open_report_queue(staff)}

    update_row = queue[(TargetType.ANNOUNCEMENT, announcement.pk)]
    assert update_row["open_count"] == 3
    assert update_row["reason_counts"] == {"spam": 2, "harassment": 1}
    assert update_row["latest_details"] == "Newest details"
    assert update_row["latest_report_id"] == newest.pk
    # The third open report hid the update, so the queue shows it as hidden.
    assert update_row["target_state"] == "hidden"
    assert update_row["target_path"] == f"/clubs/{club.slug}"
    assert queue[(TargetType.EVENT, event.pk)]["target_path"] == f"/events/{event.pk}"
    assert "reporter" not in update_row


@pytest.mark.django_db
def test_a_hidden_update_stays_on_the_queue_when_it_is_cut_to_the_limit(
    officer: User,
    staff: User,
    club: Organization,
    members: list[User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("engage.moderation.services.REPORT_QUEUE_LIMIT", 2)
    # Its reports are the oldest, so it would fall off a queue sorted by newest report alone.
    hidden = _update(officer, club, title="Hidden first")
    _report_update(members[:3], hidden)
    for index in range(3):
        newer = _update(officer, club, title=f"Newer {index}")
        report_content(members[3], TargetType.ANNOUNCEMENT, newer.pk, reason=Reason.SPAM)

    queue = open_report_queue(staff)

    assert [item["target_title"] for item in queue] == ["Hidden first", "Newer 2"]
    assert queue[0]["target_state"] == "hidden"


@pytest.mark.django_db
def test_queue_shows_hidden_and_removed_states(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    hidden = _update(officer, club, title="Hidden one")
    _report_update(members[:3], hidden)
    removed = _update(officer, club, title="Removed one")
    removed_reports = _report_update(members[:1], removed)
    resolve_content_reports(staff, removed_reports[0], action=Action.REMOVE_CONTENT)
    other = _update(officer, club, title="Another one")
    _report_update(members[:1], other)

    states = {item["target_title"]: item["target_state"] for item in open_report_queue(staff)}

    assert states["Hidden one"] == "hidden"
    assert states["Another one"] == "live"
    assert "Removed one" not in states


# ---------------------------------------------------------------------------
# Personal data
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_export_lists_own_reports_without_staff_handling_and_erasure_drops_details(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement, reason=Reason.HARASSMENT)
    resolve_content_reports(staff, report, action=Action.DISMISS, note="Staff only note.")

    exported = export_user_data(members[0])

    [row] = exported["content_reports"]
    assert row["target_type"] == "announcement"
    assert row["target_id"] == str(announcement.pk)
    assert row["details"] == f"Spam from {members[0].pk}"
    assert row["status"] == "dismissed"
    assert "handled_by" not in row and "outcome_note" not in row
    assert export_user_data(staff)["acted_references"]["content_reports_handled"] == [
        str(report.pk)
    ]

    erase_user(members[0], reason="gdpr_transient")

    kept = ContentReport.objects.get(pk=report.pk)
    assert kept.reporter_id is None
    assert kept.details == ""
    assert kept.status == ContentReport.Status.DISMISSED
    assert kept.handled_by_id == staff.pk


@pytest.mark.django_db
def test_erasing_staff_keeps_the_report_but_clears_who_handled_it(
    officer: User, staff: User, club: Organization, members: list[User]
) -> None:
    announcement = _update(officer, club)
    [report] = _report_update(members[:1], announcement)
    resolve_content_reports(staff, report, action=Action.DISMISS)

    erase_user(staff, reason="gdpr_transient")

    kept = ContentReport.objects.get(pk=report.pk)
    assert kept.handled_by_id is None
    assert kept.reporter_id == members[0].pk
    assert kept.handled_at is not None


# ---------------------------------------------------------------------------
# PostgreSQL row locks
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_postgres_racing_reports_hide_the_update_exactly_once(
    race: Any,
    officer: User,
    club: Organization,
    members: list[User],
) -> None:
    """Three reporters at once: the update hides once, and every report lands."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    announcement = _update(officer, club)

    outcomes = race(
        *[
            (
                lambda reporter=reporter: report_content(
                    reporter,
                    TargetType.ANNOUNCEMENT,
                    announcement.pk,
                    reason=Reason.SPAM,
                )
            )
            for reporter in members[:3]
        ]
    )

    assert outcomes == [None, None, None]
    assert ContentReport.objects.filter(target_id=announcement.pk).count() == 3
    assert (
        AuditEvent.objects.filter(
            action="announcement.hidden_pending_review", object_id=str(announcement.pk)
        ).count()
        == 1
    )
    assert Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at is not None
