"""API tests for event waitlists: rsvp, claim, leave, roster filter, settings and calendar."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event, Registration
from engage.events.services import (
    cancel_registration,
    create_event,
    expire_waitlist_offers,
    publish_event,
    register_for_event,
    rotate_calendar_feed_token,
    waitlist_position,
)
from engage.organizations.models import Organization


@pytest.fixture
def staff(db: Any) -> User:
    return User.objects.create_user(email="api-wl-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    return Organization.objects.create(slug="api-wl", name="API Waitlist", created_by=staff)


@pytest.fixture
def learners(db: Any) -> list[User]:
    return [User.objects.create_user(email=f"api-wl-{i}@example.edu") for i in range(4)]


def _event(
    staff: User,
    club: Organization,
    *,
    capacity: int = 1,
    mode: str = Event.WaitlistMode.AUTO,
    waitlist: bool = True,
    starts_in: timedelta = timedelta(days=3),
) -> Event:
    start = timezone.now() + starts_in
    event = create_event(
        staff,
        club,
        title="Chess social",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        capacity=capacity,
        waitlist_enabled=waitlist,
        waitlist_mode=mode,
        offer_hours=12,
    )
    return publish_event(staff, event)


def _client(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.mark.django_db
def test_rsvp_on_a_full_event_joins_the_waitlist_and_reports_the_place(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])

    response = _client(learners[1]).post(f"/api/v1/events/{event.pk}/rsvp/")

    assert response.status_code == 200
    assert response.json()["status"] == "waitlisted"
    assert response.json()["waitlist_position"] == 1


@pytest.mark.django_db
def test_rsvp_on_a_full_event_without_waitlist_is_still_refused(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club, waitlist=False)
    register_for_event(event, learners[0])

    response = _client(learners[1]).post(f"/api/v1/events/{event.pk}/rsvp/")

    assert response.status_code == 400
    assert "full" in str(response.json())


@pytest.mark.django_db
def test_event_detail_shows_the_waiting_viewer_their_place_and_counts(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])
    register_for_event(event, learners[1])
    register_for_event(event, learners[2])

    body = _client(learners[2]).get(f"/api/v1/events/{event.pk}/").json()

    assert body["registration_status"] == "waitlisted"
    assert body["waitlist_position"] == 2
    assert body["waitlist_count"] == 2
    assert body["spots_left"] == 0
    assert body["is_registered"] is False
    assert body["offer_expires_at"] is None
    assert body["waitlist_enabled"] is True
    assert body["waitlist_mode"] == "auto"
    assert body["offer_hours"] == 12


@pytest.mark.django_db
def test_offered_spot_counts_as_taken_and_is_claimable_by_its_owner(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club, mode=Event.WaitlistMode.OFFER)
    seat = register_for_event(event, learners[0])
    register_for_event(event, learners[1])
    cancel_registration(learners[0], seat)

    detail = _client(learners[1]).get(f"/api/v1/events/{event.pk}/").json()
    assert detail["registration_status"] == "offered"
    assert detail["offer_expires_at"] is not None
    assert detail["spots_left"] == 0

    claimed = _client(learners[1]).post(f"/api/v1/events/{event.pk}/claim-offer/")

    assert claimed.status_code == 200
    assert claimed.json()["status"] == "registered"
    assert claimed.json()["waitlist_position"] is None
    assert _client(learners[1]).get(f"/api/v1/events/{event.pk}/").json()["is_registered"] is True


@pytest.mark.django_db
def test_claim_is_refused_without_an_offer_and_after_expiry(
    staff: User, club: Organization, learners: list[User], monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _event(staff, club, mode=Event.WaitlistMode.OFFER)
    seat = register_for_event(event, learners[0])
    register_for_event(event, learners[1])

    no_offer = _client(learners[2]).post(f"/api/v1/events/{event.pk}/claim-offer/")
    assert no_offer.status_code == 400

    cancel_registration(learners[0], seat)
    offer = Registration.objects.get(event=event, user=learners[1])
    assert offer.offer_expires_at is not None
    monkeypatch.setattr(timezone, "now", lambda: offer.offer_expires_at + timedelta(seconds=1))

    expired = _client(learners[1]).post(f"/api/v1/events/{event.pk}/claim-offer/")
    assert expired.status_code == 400
    assert expire_waitlist_offers() == 1


@pytest.mark.django_db
def test_leave_waitlist_uses_the_cancel_rsvp_action(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])
    register_for_event(event, learners[1])

    response = _client(learners[1]).post(f"/api/v1/events/{event.pk}/cancel-rsvp/")

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert Registration.objects.get(event=event, user=learners[1]).status == "cancelled"


@pytest.mark.django_db
def test_officer_roster_filters_the_waitlist_in_queue_order(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])
    register_for_event(event, learners[1])
    register_for_event(event, learners[2])

    response = _client(staff).get(f"/api/v1/events/{event.pk}/registrations/?status=waitlisted")

    assert response.status_code == 200
    rows = response.json()
    assert [row["user"]["email"] for row in rows] == [
        learners[1].email,
        learners[2].email,
    ]
    assert [row["waitlist_position"] for row in rows] == [1, 2]


@pytest.mark.django_db
def test_roster_waitlist_filter_is_refused_to_learners_and_bad_values_are_400(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])

    learner_view = _client(learners[1]).get(f"/api/v1/events/{event.pk}/registrations/")
    assert learner_view.status_code == 403

    bad = _client(staff).get(f"/api/v1/events/{event.pk}/registrations/?status=nope")
    assert bad.status_code == 400


@pytest.mark.django_db
def test_managers_can_create_and_edit_waitlist_settings_without_touching_the_calendar(
    staff: User, club: Organization
) -> None:
    start = timezone.now() + timedelta(days=5)
    payload = {
        "organization": str(club.pk),
        "title": "Quiz night",
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=1)).isoformat(),
        "capacity": 10,
        "waitlist_enabled": True,
        "waitlist_mode": "offer",
        "offer_hours": 6,
    }
    created = _client(staff).post("/api/v1/events/", payload, format="json")
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["waitlist_enabled"] is True
    assert body["waitlist_mode"] == "offer"
    assert body["offer_hours"] == 6
    event = Event.objects.get(pk=body["id"])
    sequence = event.calendar_sequence

    edited = _client(staff).patch(
        f"/api/v1/events/{event.pk}/",
        {"waitlist_enabled": False, "waitlist_mode": "auto", "offer_hours": 48},
        format="json",
    )

    assert edited.status_code == 200, edited.content
    event.refresh_from_db()
    assert event.waitlist_enabled is False
    assert event.waitlist_mode == "auto"
    assert event.offer_hours == 48
    assert event.calendar_sequence == sequence


@pytest.mark.django_db
def test_waitlist_settings_are_validated(staff: User, club: Organization) -> None:
    start = timezone.now() + timedelta(days=5)
    base = {
        "organization": str(club.pk),
        "title": "Quiz night",
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=1)).isoformat(),
        "capacity": 10,
    }

    for extra in (
        {"waitlist_mode": "lottery"},
        {"offer_hours": 0},
        {"offer_hours": 169},
    ):
        response = _client(staff).post("/api/v1/events/", {**base, **extra}, format="json")
        assert response.status_code == 400, extra


@pytest.mark.django_db
def test_event_list_shows_waitlist_size_and_switch(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])
    register_for_event(event, learners[1])

    rows = _client(learners[2]).get("/api/v1/events/?tab=upcoming").json()["results"]
    row = next(item for item in rows if item["id"] == str(event.pk))

    assert row["waitlist_enabled"] is True
    assert row["waitlist_count"] == 1
    assert row["spots_left"] == 0


@pytest.mark.django_db
def test_calendar_feed_leaves_out_waiting_and_offered_events(
    staff: User, club: Organization, learners: list[User]
) -> None:
    waiting_event = _event(staff, club)
    register_for_event(waiting_event, learners[0])
    register_for_event(waiting_event, learners[1])
    token, _ = rotate_calendar_feed_token(learners[1])

    feed = APIClient().get(f"/api/v1/me/calendar.ics?token={token}")

    assert feed.status_code == 200
    assert "Chess social" not in feed.content.decode()


@pytest.mark.django_db
def test_manager_can_remove_a_waiting_person_but_a_learner_cannot_remove_another(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    register_for_event(event, learners[0])
    register_for_event(event, learners[1])
    register_for_event(event, learners[2])
    first_waiting = Registration.objects.get(event=event, user=learners[1])

    refused = _client(learners[2]).post(
        f"/api/v1/events/{event.pk}/remove-registration/",
        {"registration_id": str(first_waiting.pk)},
        format="json",
    )
    assert refused.status_code == 403
    assert Registration.objects.get(pk=first_waiting.pk).status == "waitlisted"

    removed = _client(staff).post(
        f"/api/v1/events/{event.pk}/remove-registration/",
        {"registration_id": str(first_waiting.pk)},
        format="json",
    )

    assert removed.status_code == 200
    assert removed.json()["status"] == "cancelled"
    assert waitlist_position(Registration.objects.get(event=event, user=learners[2])) == 1


@pytest.mark.django_db
def test_remove_registration_validates_input_and_scope(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    other = _event(staff, club)
    seat = register_for_event(other, learners[0])

    missing = _client(staff).post(
        f"/api/v1/events/{event.pk}/remove-registration/", {}, format="json"
    )
    assert missing.status_code == 400

    wrong_event = _client(staff).post(
        f"/api/v1/events/{event.pk}/remove-registration/",
        {"registration_id": str(seat.pk)},
        format="json",
    )
    assert wrong_event.status_code == 404


@pytest.mark.django_db
def test_learner_cannot_remove_another_persons_cancelled_registration(
    staff: User, club: Organization, learners: list[User]
) -> None:
    event = _event(staff, club)
    seat = register_for_event(event, learners[0])
    cancel_registration(learners[0], seat)

    response = _client(learners[1]).post(
        f"/api/v1/events/{event.pk}/remove-registration/",
        {"registration_id": str(seat.pk)},
        format="json",
    )

    assert response.status_code == 403
    assert Registration.objects.get(pk=seat.pk).status == "cancelled"
