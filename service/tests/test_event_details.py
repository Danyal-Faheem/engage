"""Event details: the online join link, accessibility notes and free food.

The join link reaches only registered people and the event's managers. It never reaches the
calendar, webhooks, notifications or the public API. Changing it on a published event notifies
registrants, the way a time or place change does, and never changes the calendar.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.events import services as event_services
from engage.events.calendar import events_calendar
from engage.events.models import Event, EventSeries
from engage.events.services import (
    create_event,
    create_event_series,
    publish_event,
    register_for_event,
    split_event_series,
    update_event,
    update_event_series_occurrence,
    update_event_series_template,
)
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.organizations.models import Organization
from engage.organizations.services import create_organization

pytestmark = pytest.mark.django_db

LINK = "https://meet.example.org/space-robotics"


def _next_tuesday_evening() -> Any:
    """Return the first Tuesday at 18:00 UTC at least ten days away."""
    day = timezone.now() + timedelta(days=10)
    days_ahead = (1 - day.weekday()) % 7
    return (day + timedelta(days=days_ahead)).replace(hour=18, minute=0, second=0, microsecond=0)


START = _next_tuesday_evening()
END = START + timedelta(hours=2)
WEEKLY = "FREQ=WEEKLY;BYDAY=TU;COUNT=4"


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff, who may publish and manage any club's events."""
    return User.objects.create_user(email="details-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club whose events the tests create."""
    return create_organization(staff, slug="details-club", name="Details Club")


@pytest.fixture
def learner(db: None) -> User:
    """A student who may register for events."""
    return User.objects.create_user(email="details-learner@example.edu")


def _published(staff: User, club: Organization, **extra: Any) -> Event:
    """Create and publish an event three days from now."""
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        staff, club, title="Mixer", starts_at=start, ends_at=start + timedelta(hours=1), **extra
    )
    published = publish_event(staff, event)
    run_pending_jobs()
    return published


def _inbox(user: User, kind: str) -> list[Notification]:
    """Return the user's inbox rows of one kind."""
    return list(Notification.objects.filter(user=user, kind=kind))


def test_create_event_keeps_a_trimmed_https_link_and_the_other_details(
    staff: User, club: Organization
) -> None:
    event = create_event(
        staff,
        club,
        title="Space talk",
        starts_at=START,
        ends_at=END,
        online_url=f"  {LINK}  ",
        accessibility_notes="Step-free entrance from the east doors.",
        free_food=True,
    )
    event.refresh_from_db()
    assert event.online_url == LINK
    assert event.accessibility_notes == "Step-free entrance from the east doors."
    assert event.free_food is True


@pytest.mark.parametrize(
    "bad_link",
    [
        "http://meet.example.org/space-robotics",
        "javascript:alert(1)",
        "meet.example.org/space-robotics",
        "https://",
    ],
)
def test_a_link_that_is_not_https_is_refused_on_the_online_url_field(
    staff: User, club: Organization, bad_link: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        create_event(staff, club, title="Talk", starts_at=START, ends_at=END, online_url=bad_link)
    assert refused.value.message_dict == {
        "online_url": ["Use a link that starts with https://."]
    }
    assert not Event.objects.filter(title="Talk").exists()


def test_a_refused_link_changes_nothing_on_a_published_event(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, online_url=LINK)
    with pytest.raises(ValidationError):
        update_event(staff, event, online_url="http://insecure.example.org/")
    event.refresh_from_db()
    assert event.online_url == LINK


def test_a_blank_link_removes_the_link(staff: User, club: Organization) -> None:
    event = _published(staff, club, online_url=LINK)
    update_event(staff, event, online_url="   ")
    event.refresh_from_db()
    assert event.online_url == ""


def test_a_new_link_on_a_published_event_notifies_registrants(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    OutboundEmail.objects.all().delete()

    update_event(staff, event, online_url=LINK)

    assert len(_inbox(learner, NotificationKind.EVENT_UPDATED)) == 1
    [queued] = OutboundEmail.objects.filter(user=learner, kind=NotificationKind.EVENT_UPDATED)
    assert queued.subject == "Mixer: time or place changed"
    # The link itself never goes out in the notice.
    assert LINK not in queued.text
    assert LINK not in queued.subject
    [inbox] = _inbox(learner, NotificationKind.EVENT_UPDATED)
    assert LINK not in inbox.body
    assert LINK not in inbox.title


def test_a_new_link_on_a_draft_notifies_nobody(
    staff: User, club: Organization, learner: User
) -> None:
    event = create_event(
        staff, club, title="Draft talk", starts_at=START, ends_at=END, status="draft"
    )
    # A registration needs a published event, so the draft check is that the update sends nothing.
    update_event(staff, event, online_url=LINK)
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_accessibility_notes_and_free_food_notify_nobody_and_keep_the_calendar_sequence(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    sequence = event.calendar_sequence
    OutboundEmail.objects.all().delete()

    update_event(staff, event, accessibility_notes="Live captions on screen.", free_food=True)

    event.refresh_from_db()
    assert event.calendar_sequence == sequence
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()
    assert not OutboundEmail.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_the_link_stays_out_of_the_calendar_webhooks_and_the_public_event_data(
    staff: User, club: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[tuple[str, dict[str, Any]]] = []

    def record(kind: Any, *, object_id: str, data: dict[str, Any]) -> None:
        emitted.append((str(kind), data))

    event = _published(staff, club)
    monkeypatch.setattr(event_services, "emit_webhook_event", record)
    sequence = event.calendar_sequence

    update_event(staff, event, online_url=LINK)

    event.refresh_from_db()
    # A link change is not a calendar change: no webhook, no sequence bump.
    assert emitted == []
    assert event.calendar_sequence == sequence
    assert LINK.encode() not in events_calendar([event])
    assert "online_url" not in event_services._event_webhook_data(event)
    assert LINK not in str(event_services._event_webhook_data(event))


def test_a_series_gives_every_date_the_link_and_the_shared_details(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Friday lab",
        event_timezone="UTC",
        online_url=LINK,
        accessibility_notes="Quiet room on request.",
        free_food=True,
    )
    dates = list(Event.objects.filter(series=series))
    assert len(dates) == 4
    assert {date.online_url for date in dates} == {LINK}
    assert {date.free_food for date in dates} == {True}
    assert {date.accessibility_notes for date in dates} == {"Quiet room on request."}


def test_the_all_scope_refuses_an_http_link_and_changes_no_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    with pytest.raises(ValidationError):
        update_event_series_template(staff, series, online_url="http://insecure.example.org/")
    assert not Event.objects.filter(series=series).exclude(online_url="").exists()


def test_the_all_scope_sets_the_link_and_free_food_on_every_upcoming_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    update_event_series_template(staff, series, online_url=LINK, free_food=True)
    series.refresh_from_db()
    assert series.online_url == LINK
    assert series.free_food is True
    assert {date.online_url for date in Event.objects.filter(series=series)} == {LINK}
    assert {date.free_food for date in Event.objects.filter(series=series)} == {True}


def test_the_this_scope_changes_one_date_and_detaches_only_that_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Lab",
        event_timezone="UTC",
        online_url=LINK,
    )
    dates = list(Event.objects.filter(series=series).order_by("starts_at"))
    chosen = dates[1]

    update_event_series_occurrence(
        staff, series, chosen.pk, online_url="https://room.example.org/lab-2"
    )

    chosen.refresh_from_db()
    assert chosen.online_url == "https://room.example.org/lab-2"
    assert chosen.series_detached is True
    for other in dates:
        if other.pk != chosen.pk:
            other.refresh_from_db()
            assert other.online_url == LINK
            assert other.series_detached is False


def test_splitting_a_series_keeps_the_link_and_the_food_flag(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Lab",
        event_timezone="UTC",
        online_url=LINK,
        free_food=True,
    )
    first = Event.objects.filter(series=series).order_by("starts_at").first()
    assert first is not None
    new_series = split_event_series(
        staff, series, first.pk, starts_at=first.starts_at + timedelta(hours=1)
    )
    assert new_series.online_url == LINK
    assert new_series.free_food is True


def test_lowering_capacity_below_registrations_names_the_capacity_field(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club)
    for index in range(2):
        register_for_event(
            event, User.objects.create_user(email=f"capacity-{index}@example.edu")
        )
    with pytest.raises(ValidationError) as refused:
        update_event(staff, event, capacity=1)
    assert refused.value.message_dict == {
        "capacity": ["Capacity cannot be below active registrations."]
    }
