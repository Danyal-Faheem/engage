"""When an event happens and who it is for: who may change that, and what each change records."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events.models import Event
from engage.events.services import create_event, publish_event, update_event
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization
from test_api import auth_header_for_user

pytestmark = pytest.mark.django_db

START = datetime(2030, 3, 5, 18, 0, tzinfo=UTC)
END = START + timedelta(hours=2)
# Used to write START and END as the same instants in another zone.
KARACHI = ZoneInfo("Asia/Karachi")


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff, who may manage any club's events."""
    return User.objects.create_user(email="schedule-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """The hosting club."""
    return create_organization(staff, slug="schedule-club", name="Schedule Club")


@pytest.fixture
def officer(club: Organization) -> User:
    """An officer of the hosting club who is not campus staff."""
    user = User.objects.create_user(email="schedule-officer@example.edu")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


def _published(staff: User, club: Organization, **fields: Any) -> Event:
    """Create and publish an event that runs from START to END."""
    values = {"title": "Mixer", "starts_at": START, "ends_at": END, **fields}
    return publish_event(staff, create_event(staff, club, **values))


def _schedule_audit(event: Event) -> list[dict[str, Any]]:
    """Return what each recorded schedule change of the event says, oldest first."""
    rows = AuditEvent.objects.filter(action="event.schedule_changed", object_id=str(event.pk))
    return [row.changes for row in rows.order_by("at")]


def test_a_time_change_is_audited_with_the_old_and_new_values(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club)
    later = END + timedelta(hours=1)

    update_event(staff, event, ends_at=later)
    update_event(staff, event, timezone="Asia/Karachi")

    assert _schedule_audit(event) == [
        {"title": "Mixer", "ends_at": [END.isoformat(), later.isoformat()]},
        {"title": "Mixer", "timezone": ["UTC", "Asia/Karachi"]},
    ]
    row = AuditEvent.objects.filter(action="event.schedule_changed").first()
    assert row is not None
    assert row.actor == staff and row.organization == club


def test_an_audience_change_is_audited_where_the_club_can_see_it(
    staff: User, club: Organization, officer: User
) -> None:
    event = _published(staff, club)

    update_event(officer, event, audience=Event.Audience.MEMBER)
    update_event(officer, event, audience=Event.Audience.MEMBER, title="Winter mixer")

    activity = APIClient().get(
        f"/api/v1/organizations/{club.pk}/audit-events/", **auth_header_for_user(officer)
    )
    rows = [row for row in activity.json()["results"] if row["action"] == "event.audience_changed"]
    assert [row["changes"] for row in rows] == [
        {"title": "Mixer", "audience": ["campus", "member"]}
    ]
    assert rows[0]["object_id"] == str(event.pk)


def test_times_sent_again_unchanged_are_not_audited(staff: User, club: Organization) -> None:
    event = _published(staff, club)

    update_event(
        staff,
        event,
        title="Winter mixer",
        starts_at=START.astimezone(KARACHI),
        ends_at=END.astimezone(KARACHI),
        timezone="UTC",
    )

    assert Event.objects.get(pk=event.pk).title == "Winter mixer"
    assert _schedule_audit(event) == []


def test_an_officer_can_change_when_an_ended_event_happened(
    staff: User, club: Organization, officer: User
) -> None:
    end = timezone.now().replace(microsecond=0) - timedelta(days=1)
    start = end - timedelta(hours=2)
    event = _published(staff, club, starts_at=start, ends_at=end)

    # Earlier, later but still in the past, into the future, and back again.
    for moved_by in (-timedelta(days=20), timedelta(hours=1), timedelta(days=30), timedelta(0)):
        response = APIClient().patch(
            f"/api/v1/events/{event.pk}/",
            {
                "starts_at": (start + moved_by).isoformat(),
                "ends_at": (end + moved_by).isoformat(),
            },
            format="json",
            **auth_header_for_user(officer),
        )

        assert response.status_code == 200, response.content
        event.refresh_from_db()
        assert (event.starts_at, event.ends_at) == (start + moved_by, end + moved_by)
    update_event(officer, event, timezone="Asia/Karachi")

    changes = _schedule_audit(event)
    assert len(changes) == 5
    assert changes[0]["ends_at"] == [end.isoformat(), (end - timedelta(days=20)).isoformat()]
    assert changes[-1] == {"title": "Mixer", "timezone": ["UTC", "Asia/Karachi"]}


def test_the_admin_records_a_time_change_only_when_the_time_changed(
    admin_client: Client, staff: User, club: Organization
) -> None:
    end = timezone.now().replace(microsecond=0) - timedelta(days=1)
    start = end - timedelta(hours=2)
    event = _published(staff, club, starts_at=start, ends_at=end)
    # The admin shows and reads times in the campus time zone.
    shown_start, shown_end = timezone.localtime(start), timezone.localtime(end)

    url = reverse("admin:events_event_change", args=[event.pk])
    form = {
        "organization": str(club.pk),
        "title": "Mixer",
        "description": "",
        "category": event.category,
        "status": event.status,
        "audience": event.audience,
        "starts_at_0": f"{shown_start:%Y-%m-%d}",
        "starts_at_1": f"{shown_start:%H:%M:%S}",
        "ends_at_0": f"{shown_end:%Y-%m-%d}",
        "ends_at_1": f"{shown_end:%H:%M:%S}",
        "timezone": "UTC",
        "location": "Room 204",
        "waitlist_mode": event.waitlist_mode,
        "offer_hours": str(event.offer_hours),
    }

    assert admin_client.post(url, form).status_code == 302

    event.refresh_from_db()
    assert event.location == "Room 204"
    assert (event.starts_at, event.ends_at) == (start, end)
    assert _schedule_audit(event) == []

    later = shown_end + timedelta(hours=1)
    form |= {"ends_at_0": f"{later:%Y-%m-%d}", "ends_at_1": f"{later:%H:%M:%S}"}
    assert admin_client.post(url, form).status_code == 302

    assert _schedule_audit(event) == [
        {"title": "Mixer", "ends_at": [end.isoformat(), (end + timedelta(hours=1)).isoformat()]}
    ]
