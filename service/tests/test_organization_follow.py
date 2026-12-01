"""Club follows: the follow API, its permissions, its idempotency and its privacy coverage."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.events.models import Event
from engage.events.services import create_event, publish_event
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.notifications.services import set_channel_preference
from engage.organizations.models import Follow, Membership, Organization
from engage.organizations.services import (
    archive_organization,
    create_membership_for_staff,
    create_organization,
    follow_organization,
)
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who creates clubs."""
    return User.objects.create_user(email="c8-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active, listed club."""
    return create_organization(staff, slug="c8-club", name="C8 Robotics Society")


@pytest.fixture
def learner(db: None) -> User:
    """A signed-in student who is not a member of anything."""
    return User.objects.create_user(email="c8-learner@example.edu")


def _follow_url(ref: object) -> str:
    """Return the follow action URL for a club id or slug."""
    return f"/api/v1/organizations/{ref}/follow/"


def _detail_url(ref: object) -> str:
    """Return the detail URL for a club id or slug."""
    return f"/api/v1/organizations/{ref}/"


@pytest.mark.django_db
def test_follow_and_unfollow_are_idempotent_and_show_on_the_club(
    api: APIClient, club: Organization, learner: User
) -> None:
    headers = auth_header_for_user(learner)

    assert api.get(_detail_url(club.pk), **headers).json()["is_following"] is False
    first = api.post(_follow_url(club.pk), **headers)
    again = api.post(_follow_url(club.pk), **headers)

    assert first.status_code == 200 and first.json() == {"is_following": True}
    assert again.status_code == 200 and again.json() == {"is_following": True}
    assert Follow.objects.filter(user=learner, organization=club).count() == 1
    assert api.get(_detail_url(club.pk), **headers).json()["is_following"] is True

    gone = api.delete(_follow_url(club.pk), **headers)
    gone_again = api.delete(_follow_url(club.pk), **headers)

    assert gone.status_code == 200 and gone.json() == {"is_following": False}
    assert gone_again.status_code == 200 and gone_again.json() == {"is_following": False}
    assert not Follow.objects.filter(user=learner, organization=club).exists()
    # Following does not make the student a member.
    assert not Membership.objects.filter(user=learner, organization=club).exists()


@pytest.mark.django_db
def test_follow_accepts_the_club_slug(api: APIClient, club: Organization, learner: User) -> None:
    response = api.post(_follow_url(club.slug), **auth_header_for_user(learner))

    assert response.status_code == 200
    assert Follow.objects.filter(user=learner, organization=club).exists()


@pytest.mark.django_db
def test_anonymous_visitors_cannot_follow(api: APIClient, club: Organization) -> None:
    response = api.post(_follow_url(club.pk))

    assert response.status_code in (401, 403)
    assert not Follow.objects.exists()


@pytest.mark.django_db
def test_unlisted_club_can_be_followed_only_by_its_members(
    api: APIClient, staff: User, learner: User
) -> None:
    hidden = create_organization(
        staff,
        slug="c8-hidden",
        name="C8 Hidden Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    member = User.objects.create_user(email="c8-hidden-member@example.edu")
    create_membership_for_staff(staff, hidden, member)

    refused = api.post(_follow_url(hidden.pk), **auth_header_for_user(learner))
    allowed = api.post(_follow_url(hidden.pk), **auth_header_for_user(member))

    assert refused.status_code == 404
    assert allowed.status_code == 200
    assert Follow.objects.filter(organization=hidden).count() == 1


@pytest.mark.django_db
def test_archived_club_cannot_be_followed(
    api: APIClient, staff: User, club: Organization, learner: User
) -> None:
    archive_organization(staff, club)

    response = api.post(_follow_url(club.pk), **auth_header_for_user(learner))

    assert response.status_code == 404
    assert not Follow.objects.exists()


@pytest.mark.django_db
def test_course_space_cannot_be_followed(api: APIClient, club: Organization, learner: User) -> None:
    Organization.objects.filter(pk=club.pk).update(kind=Organization.Kind.COURSE_SPACE)

    response = api.post(_follow_url(club.pk), **auth_header_for_user(learner))

    assert response.status_code == 400
    assert not Follow.objects.exists()


@pytest.mark.django_db
def test_student_can_stop_following_a_club_that_became_unlisted(
    api: APIClient, club: Organization, learner: User
) -> None:
    headers = auth_header_for_user(learner)
    api.post(_follow_url(club.pk), **headers)
    Organization.objects.filter(pk=club.pk).update(visibility=Organization.Visibility.UNLISTED)

    response = api.delete(_follow_url(club.pk), **headers)

    assert response.status_code == 200
    assert not Follow.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_detail_route_still_refuses_delete(api: APIClient, club: Organization, staff: User) -> None:
    # The follow action opens DELETE for its own route only. The club itself is never deleted.
    response = api.delete(_detail_url(club.pk), **auth_header_for_user(staff))

    assert response.status_code == 405
    assert Organization.objects.filter(pk=club.pk).exists()


@pytest.mark.django_db
def test_inactive_account_cannot_follow_at_the_service_layer(
    club: Organization, learner: User
) -> None:
    learner.is_active = False
    learner.save(update_fields=["is_active"])

    with pytest.raises(PermissionDenied, match="closed"):
        follow_organization(learner, club)
    assert not Follow.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_follows_leave_one_row(club: Organization, learner: User, race: Any) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")

    outcomes = race(
        lambda: follow_organization(learner, club),
        lambda: follow_organization(learner, club),
    )

    assert outcomes == [None, None]
    assert Follow.objects.filter(user=learner, organization=club).count() == 1


@pytest.mark.django_db
def test_follows_are_exported_and_erased_with_the_account(
    club: Organization, learner: User
) -> None:
    follow_organization(learner, club)

    exported = export_user_data(learner)

    assert exported["follows"] == [
        {
            "id": exported["follows"][0]["id"],
            "organization_slug": club.slug,
            "organization_name": club.name,
            "created_at": exported["follows"][0]["created_at"],
        }
    ]

    erase_user(learner, reason="c8_test")

    assert not Follow.objects.filter(user=learner).exists()
    assert export_user_data(learner)["follows"] == []


def _new_event_inbox(user: User) -> list[Notification]:
    """Return the user's inbox rows for a new event."""
    return list(Notification.objects.filter(user=user, kind=NotificationKind.NEW_EVENT))


def _publish(staff: User, club: Organization, title: str, **overrides: Any) -> Event:
    """Create and publish one upcoming event for a club."""
    start = timezone.now() + timedelta(days=4)
    draft = create_event(
        staff,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        **overrides,
    )
    publish_event(staff, draft)
    return draft


@pytest.mark.django_db
def test_follower_hears_about_a_public_event_once_through_the_job(
    staff: User, club: Organization, learner: User
) -> None:
    follow_organization(learner, club)
    member = User.objects.create_user(email="c8-both@example.edu")
    create_membership_for_staff(staff, club, member)
    follow_organization(member, club)

    _publish(staff, club, "Open to followers")
    assert _new_event_inbox(learner) == []
    assert run_pending_jobs() == 1

    assert len(_new_event_inbox(learner)) == 1
    assert len(_new_event_inbox(member)) == 1
    assert len(OutboundEmail.objects.filter(user=member, kind=NotificationKind.NEW_EVENT)) == 1


@pytest.mark.django_db
def test_followers_do_not_hear_about_members_only_events(
    staff: User, club: Organization, learner: User
) -> None:
    follow_organization(learner, club)

    _publish(staff, club, "Members only", audience=Event.Audience.MEMBER)
    run_pending_jobs()

    assert _new_event_inbox(learner) == []


@pytest.mark.django_db
def test_followers_of_an_unlisted_club_hear_nothing_when_it_is_published(
    staff: User, club: Organization, learner: User
) -> None:
    follow_organization(learner, club)
    Organization.objects.filter(pk=club.pk).update(visibility=Organization.Visibility.UNLISTED)

    _publish(staff, club, "Hidden club event")
    run_pending_jobs()

    assert _new_event_inbox(learner) == []


@pytest.mark.django_db
def test_follow_notice_respects_the_email_preference(
    staff: User, club: Organization, learner: User
) -> None:
    follow_organization(learner, club)
    set_channel_preference(learner, NotificationKind.NEW_EVENT, email=False)

    _publish(staff, club, "Quiet follower event")
    run_pending_jobs()

    assert len(_new_event_inbox(learner)) == 1
    assert OutboundEmail.objects.filter(user=learner, kind=NotificationKind.NEW_EVENT).count() == 0


@pytest.mark.django_db
def test_unfollowing_before_the_job_runs_cancels_the_notice(
    staff: User, club: Organization, learner: User
) -> None:
    follow_organization(learner, club)
    _publish(staff, club, "Unfollowed in time")
    Follow.objects.filter(user=learner, organization=club).delete()

    run_pending_jobs()

    assert _new_event_inbox(learner) == []
