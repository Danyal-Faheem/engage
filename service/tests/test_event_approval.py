"""Event approval: which publishes wait for review, and who can see a waiting event."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event, EventSeries
from engage.events.services import (
    NEW_EVENT_FANOUT_JOB,
    cancel_event,
    cancel_event_series,
    create_event,
    create_event_series,
    extend_event_series,
    publish_event,
    publish_event_series,
    rotate_calendar_feed_token,
    update_event,
)
from engage.jobs.models import Job
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization

PUBLISH_PATH = "/api/v1/events/{pk}/publish/"
CAMPUS_FEED = "/api/v1/calendar/campus.ics"


@pytest.fixture
def staff(db: Any) -> User:
    """A campus staff member, who publishes without review."""
    return User.objects.create_user(
        email="approval-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def club(staff: User) -> Organization:
    """A listed club with an officer and a member."""
    return create_organization(staff, slug="approval-club", name="Approval Club")


@pytest.fixture
def officer(club: Organization) -> User:
    """An active officer of the club."""
    user = User.objects.create_user(email="approval-officer@example.edu", display_name="Officer")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def member(club: Organization) -> User:
    """An active member of the club who is not an officer."""
    user = User.objects.create_user(email="approval-member@example.edu", display_name="Member")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.MEMBER,
    )
    return user


@pytest.fixture
def learner(db: Any) -> User:
    """A signed-in student with no club ties."""
    return User.objects.create_user(email="approval-learner@example.edu", display_name="Learner")


def _client(user: User) -> APIClient:
    """Return an API client signed in as ``user``."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _draft(actor: User, club: Organization, *, audience: str, title: str = "Spring mixer") -> Event:
    """Create a draft event three days out, for the club."""
    start = timezone.now() + timedelta(days=3)
    return create_event(
        actor,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        audience=audience,
    )


def _rows(response: Any) -> list[dict[str, Any]]:
    """Return the rows of a list response, paginated or not."""
    data = response.json()
    return data["results"] if isinstance(data, dict) else data


def _next_tuesday() -> Any:
    """Return 18:00 UTC on the first Tuesday at least two days from now, for a weekly series."""
    day = timezone.now() + timedelta(days=2)
    while day.weekday() != 1:
        day += timedelta(days=1)
    return day.replace(hour=18, minute=0, second=0, microsecond=0)


def _fanout_jobs() -> int:
    """Count queued new-event notices."""
    return Job.objects.filter(kind=NEW_EVENT_FANOUT_JOB).count()


@pytest.mark.parametrize("mode", ["none", "campus_audience", "all"])
@pytest.mark.parametrize("audience", [Event.Audience.CAMPUS, Event.Audience.MEMBER])
@pytest.mark.parametrize("actor_kind", ["officer", "staff"])
def test_publish_waits_for_review_only_where_the_setting_asks(
    settings: Any,
    staff: User,
    club: Organization,
    officer: User,
    mode: str,
    audience: str,
    actor_kind: str,
) -> None:
    """Officers' publishes wait under the setting's audiences; staff publishes never wait."""
    settings.ENGAGE_EVENT_APPROVAL = mode
    actor = officer if actor_kind == "officer" else staff
    event = _draft(officer, club, audience=audience)

    response = _client(actor).post(PUBLISH_PATH.format(pk=event.pk))

    waits = actor_kind == "officer" and (
        mode == "all" or (mode == "campus_audience" and audience == Event.Audience.CAMPUS)
    )
    expected = Event.Status.PENDING_REVIEW if waits else Event.Status.PUBLISHED
    assert response.status_code == 200
    assert response.json()["status"] == expected
    event.refresh_from_db()
    assert event.status == expected


def test_waiting_event_queues_no_new_event_notice(
    settings: Any, club: Organization, officer: User
) -> None:
    """Nobody hears about an event until a reviewer approves it."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    event = _draft(officer, club, audience=Event.Audience.CAMPUS)

    publish_event(officer, event)

    assert _fanout_jobs() == 0


def test_officer_publish_request_leaves_a_waiting_event_waiting(
    settings: Any, club: Organization, officer: User
) -> None:
    """Only staff publish a waiting event, so an officer's repeat request changes nothing."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    event = _draft(officer, club, audience=Event.Audience.CAMPUS)
    publish_event(officer, event)

    again = update_event(officer, event, status=Event.Status.PUBLISHED)

    assert again.status == Event.Status.PENDING_REVIEW
    assert _fanout_jobs() == 0


def test_waiting_event_cannot_be_cancelled(
    settings: Any, club: Organization, officer: User
) -> None:
    """A waiting event is not live, so the lifecycle does not let it be cancelled."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    event = publish_event(officer, _draft(officer, club, audience=Event.Audience.CAMPUS))

    with pytest.raises(ValidationError):
        cancel_event(officer, event)


def test_waiting_event_is_visible_only_to_its_managers_and_staff(
    settings: Any,
    staff: User,
    club: Organization,
    officer: User,
    member: User,
    learner: User,
) -> None:
    """A waiting event stays out of the list, detail, ICS and feeds for everyone else."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    settings.ENGAGE_PUBLIC_CALENDAR = True
    event = _draft(officer, club, audience=Event.Audience.CAMPUS, title="Secret waiting mixer")
    publish_event(officer, event)
    detail = f"/api/v1/events/{event.pk}/"
    ics = f"{detail}calendar.ics"

    for outsider in (member, learner):
        client = _client(outsider)
        assert str(event.pk) not in {row["id"] for row in _rows(client.get("/api/v1/events/"))}
        assert client.get(detail).status_code == 404
        assert client.get(ics).status_code == 404
        assert "Secret waiting mixer" not in _feed_text(outsider)
    anonymous = APIClient()
    assert anonymous.get(CAMPUS_FEED).status_code == 200
    assert "Secret waiting mixer" not in anonymous.get(CAMPUS_FEED).content.decode()

    for manager in (officer, staff):
        client = _client(manager)
        assert str(event.pk) in {row["id"] for row in _rows(client.get("/api/v1/events/"))}
        assert client.get(detail).status_code == 200
        assert client.get(ics).status_code == 200
    # The personal feed lists only published events the user is registered for, so no manager
    # sees a waiting event there either.
    assert "Secret waiting mixer" not in _feed_text(officer)


def _feed_text(user: User) -> str:
    """Return the personal calendar feed of ``user`` as text, using a fresh token."""
    raw_token, _ = rotate_calendar_feed_token(user)
    response = APIClient().get(f"/api/v1/me/calendar.ics?token={raw_token}")
    assert response.status_code == 200
    return response.content.decode()


def test_staff_publish_skips_review_even_for_a_waiting_event(
    settings: Any, staff: User, club: Organization, officer: User
) -> None:
    """A reviewer can publish a waiting event straight away; staff never wait for review."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    event = _draft(officer, club, audience=Event.Audience.CAMPUS)
    publish_event(officer, event)

    published = publish_event(staff, event)

    assert published.status == Event.Status.PUBLISHED


def test_time_change_on_a_published_event_does_not_re_enter_review(
    settings: Any, staff: User, club: Organization, officer: User
) -> None:
    """Changing the time of a live event leaves it live. Re-review after a change is not built."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    event = publish_event(staff, _draft(staff, club, audience=Event.Audience.CAMPUS))

    moved = update_event(
        officer,
        event,
        starts_at=event.starts_at + timedelta(hours=2),
        ends_at=event.ends_at + timedelta(hours=2),
    )

    assert moved.status == Event.Status.PUBLISHED


@pytest.mark.parametrize("mode", ["campus_audience", "all"])
def test_officer_cannot_open_a_published_members_event_to_campus(
    settings: Any, staff: User, club: Organization, officer: User, mode: str
) -> None:
    """A members-only event was never reviewed as campus. Widening it needs staff review."""
    settings.ENGAGE_EVENT_APPROVAL = mode
    event = publish_event(staff, _draft(staff, club, audience=Event.Audience.MEMBER))

    with pytest.raises(ValidationError, match="Ask staff to review"):
        update_event(officer, event, audience=Event.Audience.CAMPUS)

    opened = update_event(staff, event, audience=Event.Audience.CAMPUS)
    assert opened.audience == Event.Audience.CAMPUS


def test_widening_a_published_members_event_is_free_when_approval_is_off(
    settings: Any, staff: User, club: Organization, officer: User
) -> None:
    """With the setting off, officers may change audience as they always could."""
    settings.ENGAGE_EVENT_APPROVAL = "none"
    event = publish_event(officer, _draft(officer, club, audience=Event.Audience.MEMBER))

    opened = update_event(officer, event, audience=Event.Audience.CAMPUS)

    assert opened.audience == Event.Audience.CAMPUS


def test_draft_published_with_a_new_audience_is_judged_on_that_audience(
    settings: Any, club: Organization, officer: User
) -> None:
    """A members-only draft that becomes campus in the same publish waits for review."""
    settings.ENGAGE_EVENT_APPROVAL = "campus_audience"
    event = _draft(officer, club, audience=Event.Audience.MEMBER)

    update_event(officer, event, audience=Event.Audience.CAMPUS, status=Event.Status.PUBLISHED)

    event.refresh_from_db()
    assert event.status == Event.Status.PENDING_REVIEW


def test_series_published_under_approval_waits_and_later_dates_wait_too(
    settings: Any, club: Organization, officer: User
) -> None:
    """Dates published by an officer wait, and so do dates the background job creates later."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = _next_tuesday()
    series = create_event_series(
        officer,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=60",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        title="Weekly sync",
        event_timezone="UTC",
    )

    publish_event_series(officer, series)
    series.refresh_from_db()
    assert series.review_new_dates is True
    assert set(Event.objects.filter(series=series).values_list("status", flat=True)) == {
        Event.Status.PENDING_REVIEW
    }

    # Dates are made 52 occurrences ahead; the job extends a series once its horizon is near.
    created = extend_event_series(now=timezone.now() + timedelta(weeks=50))
    assert created > 0
    later = Event.objects.filter(series=series, status=Event.Status.PENDING_REVIEW)
    assert later.count() == Event.objects.filter(series=series).count()
    assert _fanout_jobs() == 0


def test_series_published_by_staff_is_not_held_back(
    settings: Any, staff: User, club: Organization
) -> None:
    """Staff publish a series without review, and dates made later go live as well."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = _next_tuesday()
    series = create_event_series(
        staff,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=60",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        title="Staff sync",
        event_timezone="UTC",
    )

    publish_event_series(staff, series)

    series.refresh_from_db()
    assert series.review_new_dates is False
    assert not Event.objects.filter(series=series, status=Event.Status.PENDING_REVIEW).exists()


def test_cancelling_a_series_removes_its_waiting_dates(
    settings: Any, club: Organization, officer: User
) -> None:
    """Waiting dates were never seen by members, so cancelling the series deletes them."""
    settings.ENGAGE_EVENT_APPROVAL = "all"
    start = _next_tuesday()
    series: EventSeries = create_event_series(
        officer,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=60",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        title="Cancelled sync",
        event_timezone="UTC",
    )
    publish_event_series(officer, series)
    assert Event.objects.filter(series=series).exists()

    cancel_event_series(officer, series, scope="all")

    assert not Event.objects.filter(series=series).exists()
