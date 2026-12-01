"""Tests for hiding an update pending staff review, and restoring it.

Covers visibility, edits, delivery and the emails that go with each."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.notifications import services as notification_services
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.push import PUSH_SEND_JOB
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    announcement_can_edit,
    create_membership_for_staff,
    create_organization,
    deliver_announcement_fanout,
    edit_announcement,
    hide_announcement_pending_review,
    post_announcement,
    remove_announcement,
    restore_hidden_announcement,
    visible_announcements_for,
)
from test_api import auth_header_for_user
from test_web_push import _subscribe, vapid  # noqa: F401


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user."""
    return User.objects.create_user(email="hide-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club."""
    return create_organization(staff, slug="hide-club", name="Hide Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """An officer who posts updates."""
    user = User.objects.create_user(email="hide-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """An ordinary member who receives updates."""
    user = User.objects.create_user(email="hide-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


def _post(officer: User, club: Organization) -> Announcement:
    """Post an all-members update."""
    return post_announcement(officer, club, title="Rover day", body="Bring boots.")


def _inbox(user: User, announcement: Announcement) -> list[Notification]:
    """Return a user's inbox rows for one announcement, hidden or not."""
    return list(Notification.objects.filter(user=user, announcement=announcement))


def _listed_ids(user: User) -> set[str]:
    """Return the ids of the inbox rows the member's inbox lists."""
    response = APIClient().get("/api/v1/me/notifications/", **auth_header_for_user(user))
    assert response.status_code == 200
    return {row["id"] for row in response.json()["results"]}


@pytest.mark.django_db
def test_hidden_update_leaves_members_and_inboxes_but_managers_still_see_it(
    officer: User, member: User, club: Organization, staff: User
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    assert len(_inbox(member, announcement)) == 1

    hidden = hide_announcement_pending_review(announcement, open_reports=3)

    assert hidden.hidden_pending_review_at is not None
    assert len(_inbox(member, announcement)) == 1
    assert _listed_ids(member) == set()
    assert list(visible_announcements_for(member, club)) == []
    assert [post.pk for post in visible_announcements_for(officer, club)] == [announcement.pk]
    assert [post.pk for post in visible_announcements_for(staff, club)] == [announcement.pk]
    assert AuditEvent.objects.filter(
        action="announcement.hidden_pending_review", object_id=str(announcement.pk)
    ).exists()


@pytest.mark.django_db
def test_hiding_twice_and_hiding_a_removed_update_change_nothing(
    officer: User, staff: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    hide_announcement_pending_review(announcement, open_reports=3)
    first = Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at

    hide_announcement_pending_review(announcement, open_reports=4)
    assert Announcement.objects.get(pk=announcement.pk).hidden_pending_review_at == first
    assert (
        AuditEvent.objects.filter(
            action="announcement.hidden_pending_review", object_id=str(announcement.pk)
        ).count()
        == 1
    )

    removed = _post(officer, club)
    remove_announcement(staff, removed)
    hide_announcement_pending_review(removed, open_reports=3)
    assert Announcement.objects.get(pk=removed.pk).hidden_pending_review_at is None


@pytest.mark.django_db
def test_author_cannot_edit_a_hidden_update(officer: User, club: Organization) -> None:
    announcement = _post(officer, club)
    hide_announcement_pending_review(announcement, open_reports=3)
    hidden = Announcement.objects.select_related("organization").get(pk=announcement.pk)

    assert not announcement_can_edit(officer, hidden, manages=True)
    with pytest.raises(ValidationError):
        edit_announcement(officer, hidden, title="Changed while hidden")


@pytest.mark.django_db
def test_delivery_waits_while_hidden_and_restore_delivers_once(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    hide_announcement_pending_review(announcement, open_reports=3)

    run_pending_jobs()
    assert _inbox(member, announcement) == []

    restored = restore_hidden_announcement(staff, announcement)

    assert restored.hidden_pending_review_at is None
    assert [post.pk for post in visible_announcements_for(member, club)] == [announcement.pk]
    run_pending_jobs()
    assert len(_inbox(member, announcement)) == 1
    run_pending_jobs()
    assert len(_inbox(member, announcement)) == 1
    assert AuditEvent.objects.filter(
        action="announcement.restored", object_id=str(announcement.pk)
    ).exists()


@pytest.mark.django_db
def test_restore_requeues_the_emails_dropped_when_hidden(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    dedupe_key = f"announcement:{announcement.pk}:{member.pk}"
    assert OutboundEmail.objects.filter(dedupe_key=dedupe_key).exists() is False
    run_pending_jobs()
    assert OutboundEmail.objects.filter(dedupe_key=dedupe_key).count() == 1

    hide_announcement_pending_review(announcement, open_reports=3)
    held = OutboundEmail.objects.get(dedupe_key=dedupe_key)
    assert held.status == OutboundEmail.Status.HELD

    restore_hidden_announcement(staff, announcement)
    held.refresh_from_db()
    assert held.status == OutboundEmail.Status.QUEUED
    run_pending_jobs()

    assert OutboundEmail.objects.filter(dedupe_key=dedupe_key).count() == 1


@pytest.mark.django_db
def test_restore_after_the_outbox_purge_sends_no_email_again(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    OutboundEmail.objects.filter(status=OutboundEmail.Status.QUEUED).update(
        status=OutboundEmail.Status.SENT
    )
    # The 30-day purge removes the sent emails. The inbox rows are still there.
    OutboundEmail.objects.filter(status=OutboundEmail.Status.SENT).delete()

    hide_announcement_pending_review(announcement, open_reports=3)
    restore_hidden_announcement(staff, announcement)
    run_pending_jobs()

    assert not OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT).exists()
    assert Notification.objects.filter(user=member, announcement=announcement).count() == 1


@pytest.mark.django_db
def test_removing_a_hidden_update_deletes_its_held_emails(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    hide_announcement_pending_review(announcement, open_reports=3)
    assert OutboundEmail.objects.filter(status=OutboundEmail.Status.HELD).exists()

    remove_announcement(staff, announcement)

    assert not OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT).exists()
    assert not Notification.objects.filter(user=member, announcement=announcement).exists()


@pytest.mark.django_db
def test_restoring_a_visible_update_changes_nothing(
    officer: User, staff: User, club: Organization
) -> None:
    announcement = _post(officer, club)

    restore_hidden_announcement(staff, announcement)

    assert not AuditEvent.objects.filter(
        action="announcement.restored", object_id=str(announcement.pk)
    ).exists()


@pytest.mark.django_db
def test_hidden_update_keeps_its_inbox_rows_unlisted_and_restore_keeps_their_read_state(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    row = Notification.objects.get(user=member, announcement=announcement)
    Notification.objects.filter(pk=row.pk).update(read_at=timezone.now())
    outcome = Notification.objects.create(
        user=member, kind=NotificationKind.REPORT_OUTCOME, title="Update on your report"
    )

    hide_announcement_pending_review(announcement, open_reports=3)

    assert Notification.objects.filter(pk=row.pk).exists()
    assert _listed_ids(member) == {str(outcome.pk)}
    unread = (
        APIClient().get("/api/v1/me/notifications/?unread=1", **auth_header_for_user(member)).json()
    )
    assert [item["id"] for item in unread["results"]] == [str(outcome.pk)]

    restore_hidden_announcement(staff, announcement)
    run_pending_jobs()

    assert _listed_ids(member) == {str(row.pk), str(outcome.pk)}
    assert Notification.objects.filter(user=member, announcement=announcement).count() == 1
    assert Notification.objects.get(pk=row.pk).read_at is not None


@pytest.mark.django_db
def test_mark_all_read_while_hidden_leaves_the_hidden_row_unread(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    hide_announcement_pending_review(announcement, open_reports=3)

    response = APIClient().post(
        "/api/v1/me/notifications/read/",
        {"all": True},
        format="json",
        **auth_header_for_user(member),
    )
    assert response.status_code == 200
    assert response.json()["updated"] == 0

    restore_hidden_announcement(staff, announcement)
    assert Notification.objects.get(user=member, announcement=announcement).read_at is None


@pytest.mark.django_db
def test_erasing_a_member_removes_their_held_email_so_a_restore_cannot_send_it(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    address = member.email
    hide_announcement_pending_review(announcement, open_reports=3)
    assert OutboundEmail.objects.filter(user=member, status=OutboundEmail.Status.HELD).exists()

    erase_user(member, requested_by=staff)
    restore_hidden_announcement(staff, announcement)
    run_pending_jobs()

    assert not OutboundEmail.objects.filter(user=member).exists()
    assert not OutboundEmail.objects.filter(to=address).exists()


@pytest.fixture
def sent_pushes(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record each web push the worker sends, instead of calling a push service.

    Returns:
        The keyword arguments of every ``send_web_push`` call, in order.
    """
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        notification_services, "send_web_push", lambda *args, **kwargs: sent.append(kwargs)
    )
    return sent


@pytest.mark.django_db
@pytest.mark.usefixtures("vapid")
def test_a_hidden_update_sends_no_queued_push(
    officer: User,
    member: User,
    club: Organization,
    sent_pushes: list[dict[str, Any]],
) -> None:
    _subscribe(member)
    announcement = _post(officer, club)
    deliver_announcement_fanout({"announcement_id": str(announcement.pk)})
    assert Job.objects.filter(kind=PUSH_SEND_JOB).count() == 1

    hide_announcement_pending_review(announcement, open_reports=3)
    run_pending_jobs()

    assert sent_pushes == []


@pytest.mark.django_db
@pytest.mark.usefixtures("vapid")
def test_a_removed_update_sends_no_queued_push(
    officer: User,
    staff: User,
    member: User,
    club: Organization,
    sent_pushes: list[dict[str, Any]],
) -> None:
    _subscribe(member)
    announcement = _post(officer, club)
    deliver_announcement_fanout({"announcement_id": str(announcement.pk)})
    assert Job.objects.filter(kind=PUSH_SEND_JOB).count() == 1

    remove_announcement(staff, announcement)
    run_pending_jobs()

    assert sent_pushes == []


@pytest.mark.django_db
@pytest.mark.usefixtures("vapid")
def test_removing_an_update_deletes_only_its_own_queued_pushes(
    officer: User, staff: User, member: User, club: Organization
) -> None:
    _subscribe(member)
    removed = _post(officer, club)
    kept = post_announcement(officer, club, title="Bake sale", body="Friday at noon.")
    deliver_announcement_fanout({"announcement_id": str(removed.pk)})
    deliver_announcement_fanout({"announcement_id": str(kept.pk)})
    assert Job.objects.filter(kind=PUSH_SEND_JOB).count() == 2

    remove_announcement(staff, removed)

    remaining = [job.payload["announcement_id"] for job in Job.objects.filter(kind=PUSH_SEND_JOB)]
    assert remaining == [str(kept.pk)]
