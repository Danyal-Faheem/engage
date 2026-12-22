"""Service tests for repeating events: horizon, the worker step, publishing, edit and cancel scopes.

Each test pins the clock to a Monday, so the first date (Tuesday 6 pm, New York) is always upcoming.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events.models import Event, EventSeries, Registration
from engage.events.services import (
    cancel_event_series,
    create_event_series,
    extend_event_series,
    mark_event_interest,
    publish_event_series,
    register_for_event,
    split_event_series,
    update_event_series_occurrence,
    update_event_series_template,
)
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification, NotificationKind
from engage.organizations.models import Membership, Organization

NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
FIRST = datetime(2027, 1, 5, 18, 0, tzinfo=NEW_YORK)
WEEKLY_FOUR = "FREQ=WEEKLY;BYDAY=TU;COUNT=4"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Pin the service clock to NOW and return a setter that moves it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        Function that sets the current time.
    """

    def move(when: datetime) -> None:
        monkeypatch.setattr(timezone, "now", lambda: when)

    move(NOW)
    return move


@pytest.fixture
def staff(db: Any) -> User:
    return User.objects.create_user(email="series-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    return Organization.objects.create(slug="series-club", name="Series Club", created_by=staff)


@pytest.fixture
def officer(club: Organization) -> User:
    user = User.objects.create_user(email="series-officer@example.edu")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def learner(db: Any) -> User:
    return User.objects.create_user(email="series-learner@example.edu")


def _create(
    staff: User,
    club: Organization,
    *,
    rrule: str = WEEKLY_FOUR,
    start: datetime = FIRST,
    duration: timedelta = timedelta(hours=1),
    zone: str = "America/New_York",
    **extra: Any,
) -> EventSeries:
    return create_event_series(
        staff,
        club,
        rrule=rrule,
        starts_at=start,
        ends_at=start + duration,
        title=extra.pop("title", "Robotics"),
        event_timezone=zone,
        **extra,
    )


def _dates(series: EventSeries) -> list[Event]:
    return list(Event.objects.filter(series=series).order_by("series_original_start", "pk"))


def _publish_all(staff: User, series: EventSeries) -> None:
    publish_event_series(staff, series)


def _series_audit(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("at"))


# Creation and the horizon


@pytest.mark.django_db
def test_weekly_series_creates_one_draft_per_date_in_its_zone(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)

    dates = _dates(series)
    assert len(dates) == 4
    assert all(event.status == Event.Status.DRAFT for event in dates)
    assert [event.starts_at.astimezone(NEW_YORK).hour for event in dates] == [18] * 4
    assert all(event.timezone == "America/New_York" for event in dates)
    assert all(event.ends_at - event.starts_at == timedelta(hours=1) for event in dates)
    assert all(event.creator_id == staff.pk for event in dates)
    assert dates[0].series_original_start == dates[0].starts_at
    assert series.generated_until is None  # the rule has nothing left to create
    assert series.rrule == "FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;COUNT=4"


@pytest.mark.django_db
def test_daily_series_is_capped_by_the_52_upcoming_dates(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200", start=FIRST)

    dates = _dates(series)
    assert len(dates) == 52
    assert series.generated_until == dates[-1].starts_at
    assert EventSeries.objects.get(pk=series.pk).generated_until is not None


@pytest.mark.django_db
def test_weekly_series_is_capped_by_six_months(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=200")

    dates = _dates(series)
    assert 25 <= len(dates) <= 27
    assert series.generated_until is not None
    assert series.generated_until <= NOW + timedelta(days=183)


@pytest.mark.django_db
def test_rules_over_the_hard_cap_are_refused(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    with pytest.raises(ValidationError) as caught:
        _create(staff, club, rrule="FREQ=DAILY;UNTIL=20991231T235959")

    assert "rrule" in caught.value.message_dict
    assert not EventSeries.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"rrule": "FREQ=WEEKLY;COUNT=3"}, "rrule"),
        (
            {"rrule": "FREQ=MONTHLY;COUNT=3", "start": datetime(2027, 1, 29, 18, tzinfo=NEW_YORK)},
            "rrule",
        ),
        ({"start": NOW - timedelta(days=1)}, "starts_at"),
        ({"duration": timedelta(0)}, "ends_at"),
        ({"zone": "Mars/Olympus"}, "timezone"),
    ],
)
def test_unusable_series_settings_are_refused_with_a_field_error(
    staff: User,
    club: Organization,
    clock: Callable[[datetime], None],
    kwargs: dict[str, Any],
    field: str,
) -> None:
    with pytest.raises(ValidationError) as caught:
        _create(staff, club, **kwargs)

    assert field in caught.value.message_dict
    assert not Event.objects.exists()


@pytest.mark.django_db
def test_archived_clubs_and_non_officers_cannot_create_series(
    staff: User, club: Organization, learner: User, clock: Callable[[datetime], None]
) -> None:
    with pytest.raises(PermissionDenied):
        _create(learner, club)
    club.status = Organization.Status.ARCHIVED
    club.save()
    with pytest.raises(ValidationError):
        _create(staff, club)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("zone", "start", "rrule", "hours_local", "hours_utc"),
    [
        (
            "America/New_York",
            datetime(2027, 3, 2, 18, tzinfo=NEW_YORK),
            "FREQ=WEEKLY;BYDAY=TU;COUNT=6",
            [18] * 6,
            [23, 23, 22, 22, 22, 22],
        ),
        (
            "Europe/London",
            datetime(2027, 3, 25, 19, tzinfo=LONDON),
            "FREQ=WEEKLY;BYDAY=TH;COUNT=4",
            [19] * 4,
            [19, 18, 18, 18],
        ),
    ],
)
def test_dates_keep_their_local_time_across_a_dst_change(
    staff: User,
    club: Organization,
    clock: Callable[[datetime], None],
    zone: str,
    start: datetime,
    rrule: str,
    hours_local: list[int],
    hours_utc: list[int],
) -> None:
    series = _create(staff, club, rrule=rrule, start=start, zone=zone)

    dates = _dates(series)
    tz = ZoneInfo(zone)
    assert [event.starts_at.astimezone(tz).hour for event in dates] == hours_local
    assert [event.starts_at.hour for event in dates] == hours_utc


@pytest.mark.django_db
def test_worker_step_extends_the_horizon_and_never_duplicates(
    staff: User,
    club: Organization,
    clock: Callable[[datetime], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engage.jobs import worker

    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    before = Event.objects.filter(series=series).count()
    assert before == 52

    # Thirty-nine days on, fewer than 14 days of dates are left, so the step adds more.
    later = NOW + timedelta(days=39)
    clock(later)
    worker.recover_and_enqueue()
    after = Event.objects.filter(series=series).count()

    assert after > before
    starts = [e.series_original_start for e in Event.objects.filter(series=series)]
    assert len(starts) == len(set(starts))
    assert EventSeries.objects.get(pk=series.pk).generated_until > later + timedelta(days=40)

    # A second pass finds nothing new, because the horizon is already far enough ahead.
    assert extend_event_series(now=later) == 0
    assert Event.objects.filter(series=series).count() == after


@pytest.mark.django_db
def test_one_failing_series_does_not_stop_the_others_from_extending(
    staff: User,
    club: Organization,
    clock: Callable[[datetime], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engage.events import services

    broken = _create(staff, club, rrule="FREQ=DAILY;COUNT=200", title="Broken")
    healthy = _create(staff, club, rrule="FREQ=DAILY;COUNT=200", title="Healthy")
    later = NOW + timedelta(days=39)
    clock(later)
    broken_before = Event.objects.filter(series=broken).count()
    healthy_before = Event.objects.filter(series=healthy).count()
    real_materialise = services._materialise

    def fail_for_broken(series: EventSeries, now: datetime) -> int:
        if series.pk == broken.pk:
            raise RuntimeError("simulated failure")
        return real_materialise(series, now)

    monkeypatch.setattr(services, "_materialise", fail_for_broken)

    created = extend_event_series(now=later)

    assert Event.objects.filter(series=healthy).count() > healthy_before
    assert created == Event.objects.filter(series=healthy).count() - healthy_before
    assert Event.objects.filter(series=broken).count() == broken_before


@pytest.mark.django_db
def test_publishing_makes_dates_visible_and_notifies_members_once(
    staff: User,
    club: Organization,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    Membership.objects.create(organization=club, user=learner, state=Membership.State.ACTIVE)
    series = _create(staff, club)

    publish_event_series(staff, series)
    publish_event_series(staff, series)  # a second publish changes nothing

    dates = _dates(series)
    assert all(event.status == Event.Status.PUBLISHED for event in dates)
    assert all(event.calendar_sequence == 1 for event in dates)
    assert run_pending_jobs() == 1
    notices = Notification.objects.filter(user=learner, kind=NotificationKind.NEW_EVENT)
    assert notices.count() == 1
    assert len(_series_audit("event_series.published")) == 1


@pytest.mark.django_db
def test_archived_club_series_are_not_published_split_or_extended(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    dates = _dates(series)
    generated_until = series.generated_until
    count = len(dates)
    later = NOW + timedelta(days=39)
    clock(later)
    club.status = Organization.Status.ARCHIVED
    club.save()

    with pytest.raises(ValidationError):
        publish_event_series(staff, series)
    with pytest.raises(ValidationError):
        split_event_series(staff, series, dates[1].pk)
    assert extend_event_series(now=later) == 0

    series.refresh_from_db()
    assert series.published_at is None
    assert series.generated_until == generated_until
    assert Event.objects.filter(series=series).count() == count


@pytest.mark.django_db
def test_dates_created_after_publishing_start_published(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    publish_event_series(staff, series)

    clock(NOW + timedelta(days=39))
    extend_event_series()

    assert Event.objects.filter(series=series, status=Event.Status.DRAFT).count() == 0
    assert Event.objects.filter(series=series, status=Event.Status.PUBLISHED).count() > 52


@pytest.mark.django_db
def test_creation_writes_one_audit_row_for_the_series(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)

    rows = _series_audit("event_series.created")
    assert len(rows) == 1
    assert rows[0].object_id == str(series.pk)
    assert rows[0].organization_id == club.pk
    assert rows[0].changes["occurrences"] == 4


# Edit scopes


@pytest.mark.django_db
def test_this_edit_changes_one_date_and_keeps_it_out_of_later_changes(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)
    second = _dates(series)[1]

    changed = update_event_series_occurrence(staff, series, second.pk, title="Guest speaker")

    assert changed.series_detached is True
    assert Event.objects.get(pk=second.pk).title == "Guest speaker"
    assert {e.title for e in _dates(series) if e.pk != second.pk} == {"Robotics"}
    assert EventSeries.objects.get(pk=series.pk).rrule == series.rrule


@pytest.mark.django_db
def test_this_edit_refuses_a_date_from_another_series(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)
    other = _create(staff, club, start=FIRST + timedelta(days=60))
    stranger = _dates(other)[0]

    with pytest.raises(ValidationError) as caught:
        update_event_series_occurrence(staff, series, stranger.pk, title="Nope")

    assert "occurrence" in caught.value.message_dict


@pytest.mark.django_db
def test_all_edit_changes_upcoming_dates_but_not_past_or_detached_ones(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)
    dates = _dates(series)
    update_event_series_occurrence(staff, series, dates[2].pk, title="Detached one")
    clock(dates[0].starts_at + timedelta(hours=2))  # the first date has started

    update_event_series_template(staff, series, title="Workshop", location="Lab 2")

    assert Event.objects.get(pk=dates[0].pk).title == "Robotics"
    assert Event.objects.get(pk=dates[2].pk).title == "Detached one"
    assert Event.objects.get(pk=dates[1].pk).title == "Workshop"
    assert Event.objects.get(pk=dates[3].pk).location == "Lab 2"
    series.refresh_from_db()
    assert series.title == "Workshop"


@pytest.mark.django_db
def test_all_edit_applies_to_dates_created_later(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    update_event_series_template(staff, series, title="Daily stand-up")

    clock(NOW + timedelta(days=39))
    extend_event_series()

    titles = set(Event.objects.filter(series=series).values_list("title", flat=True))
    assert titles == {"Daily stand-up"}


@pytest.mark.django_db
def test_widening_a_published_series_to_campus_sends_its_later_dates_to_review(
    settings: Any, officer: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    """Under approval a members-only series opened to campus has its later dates reviewed."""
    settings.ENGAGE_EVENT_APPROVAL = "campus_audience"
    series = _create(officer, club, rrule="FREQ=DAILY;COUNT=200", audience=Event.Audience.MEMBER)
    publish_event_series(officer, series)
    for date in _dates(series):
        # Detached dates keep their own details, so the widening leaves them alone.
        update_event_series_occurrence(officer, series, date.pk, title="Own title")

    update_event_series_template(officer, series, audience=Event.Audience.CAMPUS)
    series.refresh_from_db()
    assert series.review_new_dates is True

    clock(NOW + timedelta(days=39))
    extend_event_series()

    later = Event.objects.filter(series=series, series_detached=False)
    assert later.exists()
    assert set(later.values_list("status", flat=True)) == {Event.Status.PENDING_REVIEW}


@pytest.mark.django_db
def test_widening_refuses_while_an_upcoming_published_date_is_not_detached(
    settings: Any, officer: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    """A published, shared date is reviewed under the per-date guard, so the widening is refused."""
    settings.ENGAGE_EVENT_APPROVAL = "campus_audience"
    series = _create(officer, club, rrule="FREQ=DAILY;COUNT=5", audience=Event.Audience.MEMBER)
    publish_event_series(officer, series)

    with pytest.raises(ValidationError, match="Ask staff to review"):
        update_event_series_template(officer, series, audience=Event.Audience.CAMPUS)

    series.refresh_from_db()
    assert series.audience == Event.Audience.MEMBER
    assert series.review_new_dates is False


@pytest.mark.django_db
def test_all_edit_refuses_schedule_fields(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)

    with pytest.raises(ValidationError) as caught:
        update_event_series_template(staff, series, starts_at=FIRST)

    assert "starts_at" in caught.value.message_dict


@pytest.mark.django_db
def test_following_edit_moves_later_dates_onto_the_new_pattern_in_order(
    staff: User,
    club: Organization,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    # Five weekly dates. The change starts on the second and moves to every other week. The
    # registered third date takes the second place of the new pattern (the fourth date's day), and
    # the fourth and fifth dates have no place left, so they are deleted.
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    first, second, third, fourth, fifth = _dates(series)
    register_for_event(Event.objects.get(pk=third.pk), learner)

    new_series = split_event_series(
        staff, series, second.pk, rrule="FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;COUNT=2"
    )

    series.refresh_from_db()
    assert [e.pk for e in _dates(series)] == [first.pk]
    assert [e.pk for e in _dates(new_series)] == [second.pk, third.pk]
    moved = Event.objects.get(pk=third.pk)
    assert moved.starts_at == fourth.starts_at
    assert moved.series_detached is False
    assert Registration.objects.filter(event_id=third.pk, user=learner).exists()
    assert not Event.objects.filter(pk=fourth.pk).exists()
    assert not Event.objects.filter(pk=fifth.pk).exists()
    assert len(_series_audit("event_series.updated")) == 1


@pytest.mark.django_db
def test_following_edit_to_another_weekday_moves_the_pivot_instead_of_duplicating_it(
    staff: User,
    club: Organization,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    # Weekly on Tuesdays. The change starts on the second date and moves it to the Wednesday
    # after. The pivot keeps its registrant and must be the only event on that Wednesday.
    series = _create(staff, club)
    _publish_all(staff, series)
    first, second, third, fourth = _dates(series)
    register_for_event(Event.objects.get(pk=second.pk), learner)
    new_start = datetime(2027, 1, 13, 18, 0, tzinfo=NEW_YORK)

    new_series = split_event_series(
        staff,
        series,
        second.pk,
        rrule="FREQ=WEEKLY;BYDAY=WE;COUNT=3",
        starts_at=new_start,
        ends_at=new_start + timedelta(hours=1),
    )

    live = Event.objects.exclude(status=Event.Status.CANCELLED)
    assert list(live.filter(starts_at=new_start).values_list("pk", flat=True)) == [second.pk]
    moved = Event.objects.get(pk=second.pk)
    assert moved.series_id == new_series.pk
    assert moved.series_detached is False
    assert Registration.objects.filter(event_id=second.pk, user=learner).exists()
    assert [e.pk for e in _dates(new_series)] == [second.pk, third.pk, fourth.pk]
    assert [e.starts_at for e in _dates(new_series)] == [
        new_start,
        datetime(2027, 1, 20, 18, 0, tzinfo=NEW_YORK),
        datetime(2027, 1, 27, 18, 0, tzinfo=NEW_YORK),
    ]
    series.refresh_from_db()
    assert [e.pk for e in _dates(series)] == [first.pk]


@pytest.mark.django_db
def test_following_edit_keeps_a_cancelled_later_date_cancelled(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    _, second, third, fourth, fifth = _dates(series)
    cancel_event_series(staff, series, scope="this", occurrence_id=fourth.pk)
    new_start = second.starts_at + timedelta(hours=1)

    new_series = split_event_series(
        staff, series, second.pk, starts_at=new_start, ends_at=new_start + timedelta(hours=1)
    )

    # The cancelled date keeps its place in the new series, so no live date appears there.
    assert Event.objects.get(pk=fourth.pk).status == Event.Status.CANCELLED
    assert Event.objects.get(pk=fourth.pk).series_id == new_series.pk
    assert [e.pk for e in _dates(new_series)] == [second.pk, third.pk, fourth.pk, fifth.pk]
    live = Event.objects.filter(series=new_series).exclude(status=Event.Status.CANCELLED)
    assert sorted(live.values_list("pk", flat=True)) == sorted([second.pk, third.pk, fifth.pk])


@pytest.mark.django_db
def test_following_edit_keeps_a_later_date_edited_on_its_own_as_it_is(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    _, second, third, fourth, fifth = _dates(series)
    custom = fourth.starts_at + timedelta(hours=2)
    update_event_series_occurrence(
        staff,
        series,
        fourth.pk,
        starts_at=custom,
        ends_at=custom + timedelta(hours=1),
        location="Room 9",
    )
    new_start = second.starts_at + timedelta(minutes=30)

    new_series = split_event_series(
        staff, series, second.pk, starts_at=new_start, ends_at=new_start + timedelta(hours=1)
    )

    # The fourth date keeps the time and room it was given, and stays out of later "all" edits.
    kept = Event.objects.get(pk=fourth.pk)
    assert kept.series_id == new_series.pk
    assert kept.series_detached is True
    assert kept.starts_at == custom
    assert kept.location == "Room 9"
    # Its place in the new pattern is still taken, so the split creates no extra date for it.
    assert [e.pk for e in _dates(new_series)] == [second.pk, third.pk, fourth.pk, fifth.pk]
    assert Event.objects.filter(series=new_series).count() == 4


@pytest.mark.django_db
def test_following_edit_from_a_date_edited_on_its_own_makes_that_date_attached(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4")
    _publish_all(staff, series)
    _, second, *_ = _dates(series)
    update_event_series_occurrence(staff, series, second.pk, location="Room 9")
    assert Event.objects.get(pk=second.pk).series_detached is True

    new_series = split_event_series(staff, series, second.pk)

    # The date that starts the new series is part of it again, so later "all" edits reach it.
    pivot = Event.objects.get(pk=second.pk)
    assert pivot.series_id == new_series.pk
    assert pivot.series_detached is False
    update_event_series_template(staff, new_series, title="Renamed")
    assert Event.objects.get(pk=second.pk).title == "Renamed"


@pytest.mark.django_db
def test_following_edit_without_a_new_rule_keeps_the_remaining_count(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _, second, *_ = _dates(series)

    new_series = split_event_series(staff, series, second.pk)

    assert new_series.rrule == "FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;COUNT=4"
    assert len(_dates(new_series)) == 4
    series.refresh_from_db()
    assert len(_dates(series)) == 1


@pytest.mark.django_db
def test_following_edit_can_move_the_time_for_that_date_onwards(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3")
    _, second, _ = _dates(series)
    new_start = datetime(2027, 1, 12, 19, 0, tzinfo=NEW_YORK)

    new_series = split_event_series(
        staff,
        series,
        second.pk,
        starts_at=new_start,
        ends_at=new_start + timedelta(hours=2),
    )

    moved = Event.objects.get(pk=second.pk)
    assert moved.starts_at == new_start
    assert moved.ends_at == new_start + timedelta(hours=2)
    assert [e.starts_at.astimezone(NEW_YORK).hour for e in _dates(new_series)] == [19, 19]
    assert new_series.duration == timedelta(hours=2)


@pytest.mark.django_db
def test_following_edit_refuses_a_date_that_has_started(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)
    first, second, *_ = _dates(series)
    clock(second.starts_at + timedelta(minutes=1))

    with pytest.raises(ValidationError):
        split_event_series(staff, series, second.pk)


@pytest.mark.django_db
def test_split_series_is_never_recreated_for_removed_dates(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    dates = _dates(series)
    third = dates[2]
    new_series = split_event_series(
        staff, series, dates[5].pk, rrule="FREQ=WEEKLY;BYDAY=WE;COUNT=3"
    )

    clock(NOW + timedelta(days=39))
    extend_event_series()

    series.refresh_from_db()
    assert series.generated_until is None
    assert Event.objects.filter(pk=third.pk).exists()
    # The five dates before the change stay. The changed date and the next two take the new
    # pattern's first three Wednesdays. The rest of the old dates are removed and never return.
    assert [e.pk for e in _dates(series)] == [d.pk for d in dates[:5]]
    assert [e.pk for e in _dates(new_series)] == [d.pk for d in dates[5:8]]
    assert not Event.objects.filter(pk=dates[8].pk).exists()


@pytest.mark.django_db
def test_a_date_a_split_removes_tells_the_people_who_marked_it_interested(
    staff: User, club: Organization, learner: User, clock: Callable[[datetime], None]
) -> None:
    # Five weekly dates. The change starts on the second and keeps two, so the fourth and fifth
    # have no place left and are deleted. Deleting a date takes its Interested marks with it, so
    # the person who marked the fourth is told it was cancelled first.
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    _first, second, _third, fourth, _fifth = _dates(series)
    mark_event_interest(learner, Event.objects.get(pk=fourth.pk))

    split_event_series(staff, series, second.pk, rrule="FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;COUNT=2")

    assert not Event.objects.filter(pk=fourth.pk).exists()
    [notice] = Notification.objects.filter(
        user=learner, kind=NotificationKind.INTERESTED_EVENT_CHANGED
    )
    assert notice.title == f"{fourth.title} has been cancelled"


# Cancel scopes


@pytest.mark.django_db
def test_cancel_following_refuses_a_date_that_has_already_started(
    staff: User, club: Organization, learner: User, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    _, second, third, *_ = _dates(series)
    register_for_event(Event.objects.get(pk=second.pk), learner)
    clock(second.starts_at + timedelta(minutes=1))

    with pytest.raises(ValidationError):
        cancel_event_series(staff, series, scope="following", occurrence_id=second.pk)

    # Nothing changed: the started date keeps its registration and the later dates stay live.
    assert Event.objects.get(pk=second.pk).status == Event.Status.PUBLISHED
    assert Event.objects.get(pk=third.pk).status == Event.Status.PUBLISHED
    assert Registration.objects.filter(event_id=second.pk, user=learner).exists()
    series.refresh_from_db()
    assert series.rrule == "FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;COUNT=5"


@pytest.mark.django_db
def test_cancelling_one_published_date_notifies_its_registrants(
    staff: User,
    club: Organization,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    series = _create(staff, club)
    _publish_all(staff, series)
    second = _dates(series)[1]
    register_for_event(Event.objects.get(pk=second.pk), learner)

    cancel_event_series(staff, series, scope="this", occurrence_id=second.pk)

    assert Event.objects.get(pk=second.pk).status == Event.Status.CANCELLED
    assert Event.objects.filter(series=series, status=Event.Status.PUBLISHED).count() == 3
    assert Notification.objects.filter(user=learner, kind=NotificationKind.EVENT_CANCELLED).exists()

    clock(NOW + timedelta(days=39))
    extend_event_series()
    assert Event.objects.filter(pk=second.pk).exists()  # the cancelled date is not recreated


@pytest.mark.django_db
def test_cancel_following_stops_the_series_from_that_date(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5")
    _publish_all(staff, series)
    dates = _dates(series)

    cancel_event_series(staff, series, scope="following", occurrence_id=dates[2].pk)

    statuses = [Event.objects.get(pk=d.pk).status for d in dates]
    assert statuses == [
        Event.Status.PUBLISHED,
        Event.Status.PUBLISHED,
        Event.Status.CANCELLED,
        Event.Status.CANCELLED,
        Event.Status.CANCELLED,
    ]
    series.refresh_from_db()
    assert series.generated_until is None
    assert series.status == EventSeries.Status.ACTIVE


@pytest.mark.django_db
def test_cancel_following_deletes_unpublished_later_dates(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)
    dates = _dates(series)

    cancel_event_series(staff, series, scope="following", occurrence_id=dates[2].pk)

    assert [e.pk for e in _dates(series)] == [dates[0].pk, dates[1].pk]


@pytest.mark.django_db
def test_cancel_all_cancels_future_dates_only_and_ends_the_series(
    staff: User,
    club: Organization,
    learner: User,
    clock: Callable[[datetime], None],
) -> None:
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4")
    _publish_all(staff, series)
    dates = _dates(series)
    register_for_event(Event.objects.get(pk=dates[3].pk), learner)
    clock(dates[1].starts_at + timedelta(hours=3))  # the first two have happened

    cancel_event_series(staff, series, scope="all")

    series.refresh_from_db()
    assert series.status == EventSeries.Status.CANCELLED
    assert Event.objects.get(pk=dates[0].pk).status == Event.Status.PUBLISHED
    assert Event.objects.get(pk=dates[1].pk).status == Event.Status.PUBLISHED
    assert Event.objects.get(pk=dates[2].pk).status == Event.Status.CANCELLED
    assert Event.objects.get(pk=dates[3].pk).status == Event.Status.CANCELLED
    assert Notification.objects.filter(user=learner, kind=NotificationKind.EVENT_CANCELLED).exists()
    with pytest.raises(ValidationError):
        update_event_series_template(staff, series, title="Too late")
    assert extend_event_series(now=NOW + timedelta(days=39)) == 0


@pytest.mark.django_db
def test_cancel_all_removes_unpublished_upcoming_dates(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)

    cancel_event_series(staff, series, scope="all")

    assert not Event.objects.filter(series=series).exists()
    assert len(_series_audit("event_series.cancelled")) == 1


@pytest.mark.django_db
def test_cancel_rejects_an_unknown_scope(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    series = _create(staff, club)

    with pytest.raises(ValidationError) as caught:
        cancel_event_series(staff, series, scope="sometimes")

    assert "scope" in caught.value.message_dict


# Permissions


@pytest.mark.django_db
def test_only_club_managers_can_change_a_series(
    staff: User,
    club: Organization,
    learner: User,
    officer: User,
    clock: Callable[[datetime], None],
) -> None:
    series = _create(officer, club)
    first = _dates(series)[0]

    with pytest.raises(PermissionDenied):
        publish_event_series(learner, series)
    with pytest.raises(PermissionDenied):
        update_event_series_template(learner, series, title="Mine now")
    with pytest.raises(PermissionDenied):
        update_event_series_occurrence(learner, series, first.pk, title="Mine now")
    with pytest.raises(PermissionDenied):
        cancel_event_series(learner, series, scope="all")

    update_event_series_template(officer, series, title="Officer edit")
    assert EventSeries.objects.get(pk=series.pk).title == "Officer edit"


# PostgreSQL concurrency


@pytest.mark.django_db(transaction=True)
def test_postgres_extend_racing_cancel_all_leaves_no_live_dates_behind(
    staff: User,
    club: Organization,
    clock: Callable[[datetime], None],
    race: Any,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    series = _create(staff, club, rrule="FREQ=DAILY;COUNT=200")
    later = NOW + timedelta(days=39)
    clock(later)
    series_pk = series.pk

    def extend() -> None:
        close_old_connections()
        extend_event_series(now=later)

    def cancel() -> None:
        close_old_connections()
        cancel_event_series(staff, EventSeries.objects.get(pk=series_pk), scope="all")

    outcomes = race(extend, cancel)

    assert all(outcome is None for outcome in outcomes), outcomes
    series.refresh_from_db()
    assert series.status == EventSeries.Status.CANCELLED
    live = Event.objects.filter(series=series, starts_at__gt=later).exclude(
        status=Event.Status.CANCELLED
    )
    assert not live.exists()
    starts = list(
        Event.objects.filter(series=series).values_list("series_original_start", flat=True)
    )
    assert len(starts) == len(set(starts))


def _lock_order_positions(sql: list[str]) -> tuple[list[int], list[int]]:
    """Find where a series change locks its event rows and its organization row.

    Args:
        sql: The SQL statements the change ran, in order.

    Returns:
        The positions of the statements that lock event rows only, and of the statements that lock
        the organization row (update_event's lookup, which joins the organization). The first
        event lock must come before the first organization lock.
    """
    event_table = f'"{Event._meta.db_table}"'
    org_table = f'"{Organization._meta.db_table}"'
    event_locks = [
        index
        for index, text in enumerate(sql)
        if "FOR UPDATE OF" in text and event_table in text and org_table not in text
    ]
    org_locks = [
        index
        for index, text in enumerate(sql)
        if "FOR UPDATE" in text and "FOR UPDATE OF" not in text and org_table in text
    ]
    return event_locks, org_locks


@pytest.mark.django_db
def test_postgres_series_changes_lock_every_date_before_the_organization(
    staff: User, club: Organization, clock: Callable[[datetime], None]
) -> None:
    # update_event locks an event and then its organization. A change that locks dates one at a
    # time can hold the organization while a registration waits on a later date, which deadlocks.
    # Every date a series change touches must be locked before the first organization lock.
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    series = _create(staff, club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4")
    _publish_all(staff, series)
    _, second, *_ = _dates(series)
    moved = second.starts_at + timedelta(minutes=30)
    clock(second.starts_at - timedelta(days=1))

    with CaptureQueriesContext(connection) as template_queries:
        update_event_series_template(staff, series, title="Renamed")
    event_locks, org_locks = _lock_order_positions(
        [query["sql"] for query in template_queries.captured_queries]
    )
    assert event_locks and org_locks
    assert min(event_locks) < min(org_locks)

    with CaptureQueriesContext(connection) as split_queries:
        split_event_series(
            staff, series, second.pk, starts_at=moved, ends_at=moved + timedelta(hours=1)
        )
    event_locks, org_locks = _lock_order_positions(
        [query["sql"] for query in split_queries.captured_queries]
    )
    assert event_locks and org_locks
    assert min(event_locks) < min(org_locks)


@pytest.mark.django_db
def test_event_admin_does_not_let_staff_edit_the_series_link(
    staff: User, club: Organization, clock: Callable[[datetime], None], rf: Any
) -> None:
    from django.contrib import admin as django_admin

    series = _create(staff, club)
    date = _dates(series)[0]
    event_admin = django_admin.site._registry[Event]
    request = rf.get("/admin/")
    request.user = staff

    form_fields = event_admin.get_form(request, date).base_fields

    assert {"series", "series_original_start", "series_detached"}.isdisjoint(form_fields)
