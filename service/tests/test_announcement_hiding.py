"""Tests for hiding an update pending staff review, and restoring it.

Covers visibility, edits, delivery and the emails that go with each."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.organizations.models import Announcement, Membership, Organization
from engage.organizations.services import (
    announcement_can_edit,
    create_membership_for_staff,
    create_organization,
    edit_announcement,
    hide_announcement_pending_review,
    post_announcement,
    remove_announcement,
    restore_hidden_announcement,
    visible_announcements_for,
)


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
    """Return a user's inbox rows for one announcement."""
    return list(Notification.objects.filter(user=user, announcement=announcement))


@pytest.mark.django_db
def test_hidden_update_leaves_members_and_inboxes_but_managers_still_see_it(
    officer: User, member: User, club: Organization, staff: User
) -> None:
    announcement = _post(officer, club)
    run_pending_jobs()
    assert len(_inbox(member, announcement)) == 1

    hidden = hide_announcement_pending_review(announcement, open_reports=3)

    assert hidden.hidden_pending_review_at is not None
    assert _inbox(member, announcement) == []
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
    assert not OutboundEmail.objects.filter(dedupe_key=dedupe_key).exists()

    restore_hidden_announcement(staff, announcement)
    run_pending_jobs()

    assert OutboundEmail.objects.filter(dedupe_key=dedupe_key).count() == 1
    assert OutboundEmail.objects.filter(kind=NotificationKind.ANNOUNCEMENT).count() >= 1


@pytest.mark.django_db
def test_restoring_a_visible_update_changes_nothing(
    officer: User, staff: User, club: Organization
) -> None:
    announcement = _post(officer, club)

    restore_hidden_announcement(staff, announcement)

    assert not AuditEvent.objects.filter(
        action="announcement.restored", object_id=str(announcement.pk)
    ).exists()
