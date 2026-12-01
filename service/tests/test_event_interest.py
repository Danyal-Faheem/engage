"""Event "Interested" bookmarks: the API, visibility, idempotency and privacy coverage."""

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
from engage.events.models import Event, EventInterest, Registration
from engage.events.services import (
    create_event,
    mark_event_interest,
    publish_event,
    register_for_event,
)
from engage.notifications.models import Notification
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_membership_for_staff, create_organization
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who creates clubs and events."""
    return User.objects.create_user(email="c8-ev-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active, listed club."""
    return create_organization(staff, slug="c8-ev-club", name="C8 Event Club")


@pytest.fixture
def learner(db: None) -> User:
    """A signed-in student who is not a member of the club."""
    return User.objects.create_user(email="c8-ev-learner@example.edu")


def _published(staff: User, club: Organization, title: str, **overrides: Any) -> Event:
    """Create and publish one upcoming event."""
    start = timezone.now() + timedelta(days=3)
    draft = create_event(
        staff,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        **overrides,
    )
    return publish_event(staff, draft)


def _interest_url(event: Event | str) -> str:
    """Return the interest action URL for an event."""
    pk = event.pk if isinstance(event, Event) else event
    return f"/api/v1/events/{pk}/interest/"


@pytest.mark.django_db
def test_interest_is_a_repeatable_bookmark_that_shows_on_the_event(
    api: APIClient, staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "Bookmarked talk")
    headers = auth_header_for_user(learner)

    assert api.get(f"/api/v1/events/{event.pk}/", **headers).json()["is_interested"] is False
    first = api.post(_interest_url(event), **headers)
    again = api.post(_interest_url(event), **headers)

    assert first.status_code == 200 and first.json() == {"is_interested": True}
    assert again.status_code == 200 and again.json() == {"is_interested": True}
    assert EventInterest.objects.filter(user=learner, event=event).count() == 1
    assert api.get(f"/api/v1/events/{event.pk}/", **headers).json()["is_interested"] is True
    listed = api.get("/api/v1/events/", **headers).json()["results"]
    assert [row["is_interested"] for row in listed if row["id"] == str(event.pk)] == [True]

    gone = api.delete(_interest_url(event), **headers)
    gone_again = api.delete(_interest_url(event), **headers)

    assert gone.status_code == 200 and gone.json() == {"is_interested": False}
    assert gone_again.status_code == 200 and gone_again.json() == {"is_interested": False}
    assert not EventInterest.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_interest_is_not_an_rsvp_and_sends_no_notice(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "No seat taken")

    mark_event_interest(learner, event)

    assert not Registration.objects.filter(user=learner).exists()
    assert not Notification.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_a_student_cannot_mark_an_event_they_cannot_see(
    api: APIClient, staff: User, club: Organization, learner: User
) -> None:
    draft_start = timezone.now() + timedelta(days=5)
    draft = create_event(
        staff,
        club,
        title="Still a draft",
        starts_at=draft_start,
        ends_at=draft_start + timedelta(hours=1),
    )
    members_only = _published(staff, club, "Members only", audience=Event.Audience.MEMBER)
    headers = auth_header_for_user(learner)

    draft_response = api.post(_interest_url(draft), **headers)
    members_response = api.post(_interest_url(members_only), **headers)

    assert draft_response.status_code == 404
    assert members_response.status_code == 404
    assert not EventInterest.objects.exists()


@pytest.mark.django_db
def test_a_member_can_mark_a_members_only_event(
    api: APIClient, staff: User, club: Organization
) -> None:
    member = User.objects.create_user(email="c8-ev-member@example.edu")
    create_membership_for_staff(staff, club, member)
    members_only = _published(staff, club, "Members only", audience=Event.Audience.MEMBER)

    response = api.post(_interest_url(members_only), **auth_header_for_user(member))

    assert response.status_code == 200
    assert EventInterest.objects.filter(user=member, event=members_only).exists()


@pytest.mark.django_db
def test_clearing_a_mark_on_an_event_that_became_invisible_still_works(
    api: APIClient, staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "Later cancelled")
    mark_event_interest(learner, event)
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.ARCHIVED)

    response = api.delete(_interest_url(event), **auth_header_for_user(learner))

    assert response.status_code == 200
    assert not EventInterest.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_clearing_a_mark_with_a_bad_id_changes_nothing(api: APIClient, learner: User) -> None:
    response = api.delete("/api/v1/events/not-a-uuid/interest/", **auth_header_for_user(learner))

    assert response.status_code == 200
    assert response.json() == {"is_interested": False}


@pytest.mark.django_db
def test_the_event_route_still_refuses_delete(
    api: APIClient, staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Keep me")

    response = api.delete(f"/api/v1/events/{event.pk}/", **auth_header_for_user(staff))

    assert response.status_code == 405
    assert Event.objects.filter(pk=event.pk).exists()


@pytest.mark.django_db
def test_anonymous_visitors_cannot_mark_events(
    api: APIClient, staff: User, club: Organization
) -> None:
    event = _published(staff, club, "Signed in only")

    response = api.post(_interest_url(event))

    assert response.status_code in (401, 403)
    assert not EventInterest.objects.exists()


@pytest.mark.django_db
def test_closed_account_cannot_mark_events_at_the_service_layer(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "Closed account")
    learner.is_active = False
    learner.save(update_fields=["is_active"])

    with pytest.raises(PermissionDenied, match="closed"):
        mark_event_interest(learner, event)
    assert not EventInterest.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_marks_leave_one_row(
    staff: User, club: Organization, learner: User, race: Any
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    event = _published(staff, club, "Raced bookmark")

    outcomes = race(
        lambda: mark_event_interest(learner, event),
        lambda: mark_event_interest(learner, event),
    )

    assert outcomes == [None, None]
    assert EventInterest.objects.filter(user=learner, event=event).count() == 1


@pytest.mark.django_db
def test_interest_is_exported_and_erased_with_the_account(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "Exported bookmark")
    mark_event_interest(learner, event)

    exported = export_user_data(learner)["event_interests"]

    assert [row["event_title"] for row in exported] == ["Exported bookmark"]
    assert set(exported[0]) == {"id", "event_id", "event_title", "created_at"}

    erase_user(learner, reason="c8_test")

    assert not EventInterest.objects.filter(user=learner).exists()
    assert export_user_data(learner)["event_interests"] == []


@pytest.mark.django_db
def test_membership_is_unaffected_by_interest(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club, "Not a member")

    mark_event_interest(learner, event)

    assert not Membership.objects.filter(user=learner, organization=club).exists()
    # Registration still works for the same student afterwards.
    assert register_for_event(event, learner).status == Registration.Status.REGISTERED
