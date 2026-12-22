"""Tests for the daily analytics rollups: counts, idempotency, gap fill and revisions."""

from __future__ import annotations

import datetime
from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Attendance, Event, RecordSource, Registration
from engage.events.services import (
    add_co_host,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    void_attendance,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_membership_for_staff, create_organization
from engage.reports.models import CampusDailyStats, OrgDailyStats
from engage.reports.services import (
    REVISE_AFTER,
    ROLLUP_LOOKBACK_DAYS,
    organization_report,
    report_window,
    roll_up_day,
    roll_up_recent_days,
    suppress_small_count,
)

# Every fixture event starts on this campus day (UTC). The tests use a fixed past day so that
# the outcome does not depend on the date the suite runs.
DAY = datetime.date(2026, 10, 5)


def _at(day: datetime.date, hour: int = 18, minute: int = 0) -> datetime.datetime:
    """Return a UTC datetime on a day.

    Args:
        day: The day.
        hour: Hour of day.
        minute: Minute of hour.

    Returns:
        An aware UTC datetime.
    """
    return datetime.datetime.combine(day, datetime.time(hour, minute), tzinfo=datetime.UTC)


def _user(email: str, *, share: bool = True) -> User:
    """Create a student account.

    Args:
        email: Login email.
        share: The course-signal sharing flag.

    Returns:
        The user.
    """
    return User.objects.create_user(
        email=email,
        display_name=email.split("@")[0].title(),
        share_course_signals=share,
    )


def _event(
    staff: User,
    org: Organization,
    *,
    day: datetime.date,
    title: str,
    category: str = Event.Category.WORKSHOP,
) -> Event:
    """Create a published event and move it onto a campus day.

    Args:
        staff: Acting staff user.
        org: Hosting organization.
        day: Day the event starts on.
        title: Event title.
        category: Event category.

    Returns:
        The published event.
    """
    now = timezone.now()
    event = create_event(
        staff,
        org,
        title=title,
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
        category=category,
    )
    event = publish_event(staff, event)
    Event.objects.filter(pk=event.pk).update(starts_at=_at(day), ends_at=_at(day, 20))
    event.refresh_from_db()
    return event


def _join(staff: User, org: Organization, user: User, joined: datetime.date) -> Membership:
    """Create an active membership whose join date is a past day.

    Args:
        staff: Acting staff user.
        org: Organization joined.
        user: The member.
        joined: Day of the decision.

    Returns:
        The membership.
    """
    membership = create_membership_for_staff(staff, org, user, state=Membership.State.ACTIVE)
    Membership.objects.filter(pk=membership.pk).update(decision_at=_at(joined, 9))
    return membership


@pytest.fixture
def staff(db: Any) -> User:
    """A campus staff account."""
    return User.objects.create_user(email="staff@campus.edu", display_name="Staff", is_staff=True)


@pytest.fixture
def world(staff: User) -> dict[str, Any]:
    """Build a small campus whose numbers are worked out by hand for DAY.

    Club A has officer, members u1..u4. Club B has u5. Course space has a learner who opted out
    of course signals (opted_out) and one who did not (learner). Events on DAY:

    - E1, club A: u1 attended, u2 attended then voided, u3 no-show, u4 cancelled.
    - E2, club B with club A as co-host: u1 and u5 attended.
    - E3, club A, cancelled: u1 registered, not counted.
    - E4, course space: opted_out attended, learner attended. Only learner counts.
    - E0, club B, three days earlier: u5 attended, so u5 is not a first-timer on DAY.

    Returns:
        Named users, organizations and events.
    """
    officer = _user("officer@campus.edu")
    u1, u2, u3, u4, u5 = (_user(f"u{i}@campus.edu") for i in range(1, 6))
    opted_out = _user("optout@campus.edu", share=False)
    learner = _user("learner@campus.edu")

    club_a = create_organization(staff, slug="club-a", name="Club A", kind=Organization.Kind.CLUB)
    club_b = create_organization(staff, slug="club-b", name="Club B", kind=Organization.Kind.CLUB)
    space = Organization.objects.create(
        slug="course-space",
        name="Course space",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
        membership_policy=Organization.MembershipPolicy.CLOSED,
    )

    _join(staff, club_a, officer, DAY - datetime.timedelta(days=30))
    for user in (u1, u2, u3, u4):
        _join(staff, club_a, user, DAY)
    _join(staff, club_b, u5, DAY - datetime.timedelta(days=10))
    _join(staff, space, opted_out, DAY)
    _join(staff, space, learner, DAY)

    e0 = _event(staff, club_b, day=DAY - datetime.timedelta(days=3), title="Earlier")
    e1 = _event(staff, club_a, day=DAY, title="Workshop")
    e2 = _event(staff, club_b, day=DAY, title="Social", category=Event.Category.SOCIAL)
    e3 = _event(staff, club_a, day=DAY, title="Cancelled")
    e4 = _event(staff, space, day=DAY, title="Lab")
    add_co_host(staff, e2, club_a)

    regs = {
        "e0_u5": register_for_event(e0, u5),
        "e1_u1": register_for_event(e1, u1),
        "e1_u2": register_for_event(e1, u2),
        "e1_u3": register_for_event(e1, u3),
        "e1_u4": register_for_event(e1, u4),
        "e2_u1": register_for_event(e2, u1),
        "e2_u5": register_for_event(e2, u5),
        "e3_u1": register_for_event(e3, u1),
        "e4_opted_out": register_for_event(e4, opted_out),
        "e4_learner": register_for_event(e4, learner),
    }
    check_in_registration(staff, regs["e0_u5"], checked_in_at=_at(DAY - datetime.timedelta(days=3)))
    check_in_registration(staff, regs["e1_u1"], checked_in_at=_at(DAY, 18, 5))
    check_in_registration(staff, regs["e1_u2"], checked_in_at=_at(DAY, 18, 6))
    void_attendance(staff, Attendance.objects.get(registration=regs["e1_u2"]))
    check_in_registration(staff, regs["e2_u1"], checked_in_at=_at(DAY, 18, 10))
    check_in_registration(staff, regs["e2_u5"], checked_in_at=_at(DAY, 18, 11))
    check_in_registration(staff, regs["e4_opted_out"], checked_in_at=_at(DAY, 18, 12))
    check_in_registration(staff, regs["e4_learner"], checked_in_at=_at(DAY, 18, 13))
    cancel_registration(staff, regs["e1_u4"])
    Event.objects.filter(pk=e3.pk).update(status=Event.Status.CANCELLED)

    return {
        "staff": staff,
        "club_a": club_a,
        "club_b": club_b,
        "space": space,
        "u1": u1,
        "u5": u5,
        "opted_out": opted_out,
        "learner": learner,
        "events": {"e0": e0, "e1": e1, "e2": e2, "e4": e4},
    }


def _org_row(org: Organization, day: datetime.date = DAY) -> OrgDailyStats:
    """Fetch one organization's rollup row for a day.

    Args:
        org: Organization.
        day: Campus day.

    Returns:
        The stored row.
    """
    return OrgDailyStats.objects.get(organization=org, date=day)


@pytest.mark.django_db
def test_rollup_counts_match_hand_computed_values(world: dict[str, Any]) -> None:
    """Check each organization and the campus against the counts worked out for the fixture."""
    roll_up_day(DAY)

    club_a = _org_row(world["club_a"])
    assert club_a.events_held == 1
    assert club_a.rsvps == 3  # u1, u2, u3; u4 cancelled and e3 cancelled are not counted
    assert club_a.attendances == 1  # u2 voided
    assert club_a.unique_attendees == 1
    assert club_a.no_shows == 2
    assert club_a.new_members == 4  # u1..u4 joined that day
    assert club_a.active_members == 5  # officer plus u1..u4

    club_b = _org_row(world["club_b"])
    assert club_b.events_held == 1
    assert club_b.rsvps == 2
    assert club_b.attendances == 2
    assert club_b.unique_attendees == 2
    assert club_b.no_shows == 0
    assert club_b.new_members == 0
    assert club_b.active_members == 1  # u5, joined earlier

    space = _org_row(world["space"])
    assert space.events_held == 1
    assert space.rsvps == 1  # the opted-out learner is left out
    assert space.attendances == 1
    assert space.unique_attendees == 1
    assert space.new_members == 1
    assert space.active_members == 1

    campus = CampusDailyStats.objects.get(date=DAY)
    assert campus.events_held == 3
    assert campus.rsvps == 6
    assert campus.attendances == 4
    assert campus.no_shows == 2
    assert campus.unique_attendees == 3  # u1, u5, learner
    assert campus.first_time_attendees == 2  # u1 and learner; u5 attended before
    assert campus.new_members == 4  # clubs only
    assert campus.active_members == 6  # clubs only


@pytest.mark.django_db
def test_rollup_agrees_with_raw_attendance_rows(world: dict[str, Any]) -> None:
    """Cross-check the stored attendance and RSVP counts against raw ORM rows."""
    roll_up_day(DAY)
    raw_attended = Attendance.objects.filter(
        checked_in_at__isnull=False,
        voided_at__isnull=True,
        registration__status=Registration.Status.REGISTERED,
        registration__event__status=Event.Status.PUBLISHED,
        registration__event__starts_at__date=DAY,
        registration__event__organization=world["club_a"],
    ).count()
    assert raw_attended == _org_row(world["club_a"]).attendances
    raw_rsvps = Registration.objects.filter(
        status=Registration.Status.REGISTERED,
        event__status=Event.Status.PUBLISHED,
        event__starts_at__date=DAY,
        event__organization=world["club_a"],
    ).count()
    assert raw_rsvps == _org_row(world["club_a"]).rsvps


@pytest.mark.django_db
def test_co_host_counts_for_host_only(world: dict[str, Any]) -> None:
    """A co-hosted event adds to the host's counts and not to the co-host's."""
    roll_up_day(DAY)
    assert _org_row(world["club_b"]).events_held == 1
    assert _org_row(world["club_a"]).events_held == 1  # only E1, its own event


@pytest.mark.django_db
def test_rollup_is_idempotent_and_revisable(world: dict[str, Any]) -> None:
    """Running a day twice leaves the same rows, and a later void changes the stored count."""
    roll_up_day(DAY)
    before = list(
        OrgDailyStats.objects.order_by("organization_id").values_list(
            "organization_id", "attendances", "no_shows"
        )
    )
    roll_up_day(DAY)
    assert (
        list(
            OrgDailyStats.objects.order_by("organization_id").values_list(
                "organization_id", "attendances", "no_shows"
            )
        )
        == before
    )
    assert CampusDailyStats.objects.filter(date=DAY).count() == 1

    attendance = Attendance.objects.get(
        registration__user=world["u1"], registration__event=world["events"]["e1"]
    )
    void_attendance(world["staff"], attendance)
    roll_up_day(DAY)
    assert _org_row(world["club_a"]).attendances == 0
    assert _org_row(world["club_a"]).no_shows == 3


@pytest.mark.django_db
def test_gap_fill_is_capped_and_then_quiet(world: dict[str, Any]) -> None:
    """A first pass fills the last 30 complete days. A second pass at the same time does nothing."""
    now = _at(DAY + datetime.timedelta(days=2), 12)
    done = roll_up_recent_days(now=now)
    assert len(done) == ROLLUP_LOOKBACK_DAYS
    assert done[-1] == DAY + datetime.timedelta(days=1)
    CampusDailyStats.objects.update(computed_at=now - datetime.timedelta(minutes=30))
    assert roll_up_recent_days(now=now) == []


@pytest.mark.django_db
def test_outage_gap_rolls_up_the_missing_days(world: dict[str, Any]) -> None:
    """Days after the newest rollup are filled on the next pass."""
    now = _at(DAY + datetime.timedelta(days=4), 12)
    roll_up_day(DAY)
    roll_up_day(DAY + datetime.timedelta(days=1))
    CampusDailyStats.objects.update(computed_at=now - datetime.timedelta(minutes=30))
    assert roll_up_recent_days(now=now) == [
        DAY + datetime.timedelta(days=2),
        DAY + datetime.timedelta(days=3),
    ]


@pytest.mark.django_db
def test_recent_stale_days_are_recomputed(world: dict[str, Any]) -> None:
    """Days in the last week whose rollup is over an hour old are recomputed once."""
    now = _at(DAY + datetime.timedelta(days=2), 12)
    roll_up_day(DAY)
    CampusDailyStats.objects.update(computed_at=now - REVISE_AFTER - datetime.timedelta(minutes=5))
    OrgDailyStats.objects.update(computed_at=now - REVISE_AFTER - datetime.timedelta(minutes=5))
    done = roll_up_recent_days(now=now)
    assert DAY in done
    # The pass wrote fresh rollups, so nothing is stale on a second pass at the same moment.
    assert roll_up_recent_days(now=now) == []


@pytest.mark.django_db
def test_one_failing_day_does_not_stop_the_pass(world: dict[str, Any]) -> None:
    """A day that raises is logged and skipped. The other days still roll up."""
    now = _at(DAY + datetime.timedelta(days=2), 12)
    real = roll_up_day
    failing = DAY + datetime.timedelta(days=1)

    def flaky(day: datetime.date) -> None:
        if day == failing:
            raise RuntimeError("boom")
        real(day)

    with mock.patch("engage.reports.services.roll_up_day", side_effect=flaky):
        done = roll_up_recent_days(now=now)
    assert failing not in done
    assert DAY in done


@pytest.mark.django_db
def test_imported_events_and_joins_are_counted_apart(staff: User) -> None:
    club = create_organization(staff, slug="rep-imported", name="Imported Club")
    member = _user("rep-imported@campus.edu")
    membership = _join(staff, club, member, DAY)
    Membership.objects.filter(pk=membership.pk).update(origin=Membership.Origin.IMPORTED)
    event = _event(staff, club, day=DAY, title="Old gala")
    Event.objects.filter(pk=event.pk).update(source=RecordSource.IMPORTED)
    came = Registration.objects.create(event=event, user=member)
    Attendance.objects.create(
        registration=came, checked_in_at=_at(DAY), source=RecordSource.IMPORTED
    )
    Registration.objects.create(event=event, user=_user("rep-no-record@campus.edu"))

    roll_up_day(DAY)
    row = _org_row(club)
    campus = CampusDailyStats.objects.get(date=DAY)
    report = organization_report(club, report_window(DAY, DAY))

    assert (row.events_held, row.rsvps, row.attendances, row.no_shows) == (0, 0, 0, 0)
    assert (row.new_members, row.active_members) == (0, 1)
    assert (campus.events_held, campus.no_shows, campus.new_members) == (0, 0, 0)
    assert report["events"] == []
    assert report["totals"]["unique_attendees"] == 0
    assert report["imported_history"] == {"events": 1, "attendances": 1}


@pytest.mark.django_db
def test_membership_join_dates_follow_the_decision(world: dict[str, Any]) -> None:
    """A membership that joins after a day is not counted as active on that day."""
    late = create_membership_for_staff(
        world["staff"], world["club_b"], _user("late@campus.edu"), state=Membership.State.ACTIVE
    )
    Membership.objects.filter(pk=late.pk).update(decision_at=_at(DAY + datetime.timedelta(days=1)))
    roll_up_day(DAY)
    assert _org_row(world["club_b"]).active_members == 1


@pytest.mark.django_db
def test_campus_day_uses_the_campus_time_zone(world: dict[str, Any]) -> None:
    """An event at 02:00 UTC is 22:00 the day before in New York, so it counts on that day."""
    late_event = _event(
        world["staff"], world["club_b"], day=DAY + datetime.timedelta(days=1), title="Late"
    )
    Event.objects.filter(pk=late_event.pk).update(
        starts_at=_at(DAY + datetime.timedelta(days=1), 2),
        ends_at=_at(DAY + datetime.timedelta(days=1), 3),
    )
    next_day = DAY + datetime.timedelta(days=1)
    with override_settings(TIME_ZONE="UTC"):
        roll_up_day(next_day)
        assert _org_row(world["club_b"], next_day).events_held == 1  # 02:00 on the next day
    with override_settings(TIME_ZONE="America/New_York"):
        roll_up_day(DAY)
        roll_up_day(next_day)
        # New York: 22:00 on DAY (the social on DAY is at 14:00 New York time), so DAY has two.
        assert _org_row(world["club_b"], DAY).events_held == 2
        assert _org_row(world["club_b"], next_day).events_held == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("day", "first_instant", "next_day_starts"),
    [
        # London puts the clocks back on this day, which lasts 25 hours.
        (
            datetime.date(2026, 10, 25),
            datetime.datetime(2026, 10, 24, 23, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 10, 26, 0, 0, tzinfo=datetime.UTC),
        ),
        # And forward on this one, which lasts 23 hours.
        (
            datetime.date(2026, 3, 29),
            datetime.datetime(2026, 3, 29, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 3, 29, 23, 0, tzinfo=datetime.UTC),
        ),
    ],
)
def test_a_clock_change_day_counts_each_event_once(
    world: dict[str, Any],
    day: datetime.date,
    first_instant: datetime.datetime,
    next_day_starts: datetime.datetime,
) -> None:
    """Events at both edges of a day that is not 24 hours long count on that day or the next."""
    minute = datetime.timedelta(minutes=1)
    for number, starts_at in enumerate(
        (first_instant - minute, first_instant, next_day_starts - minute, next_day_starts)
    ):
        event = _event(world["staff"], world["club_b"], day=DAY, title=f"Edge {number}")
        Event.objects.filter(pk=event.pk).update(starts_at=starts_at, ends_at=starts_at + minute)

    with override_settings(TIME_ZONE="Europe/London"):
        for offset in (-1, 0, 1):
            roll_up_day(day + datetime.timedelta(days=offset))

    held = [
        _org_row(world["club_b"], day + datetime.timedelta(days=offset)).events_held
        for offset in (-1, 0, 1)
    ]
    assert held == [1, 2, 1]


@pytest.mark.django_db
def test_setting_the_zone_moves_the_last_seven_days_and_the_command_moves_the_rest(
    world: dict[str, Any],
) -> None:
    """The oldest recomputed day meets a day with the old bounds, so an event can fall between.

    The event starts at 02:00 UTC on 13 October, which is 19:00 on 12 October in Los Angeles.
    """
    now = _at(datetime.date(2026, 10, 20), 14)
    event = _event(world["staff"], world["club_b"], day=DAY, title="Evening")
    starts_at = _at(datetime.date(2026, 10, 13), 2)
    Event.objects.filter(pk=event.pk).update(
        starts_at=starts_at, ends_at=starts_at + datetime.timedelta(hours=1)
    )

    def held() -> list[int]:
        return [
            _org_row(world["club_b"], datetime.date(2026, 10, day)).events_held for day in (12, 13)
        ]

    with override_settings(TIME_ZONE="UTC"):
        roll_up_recent_days(now=now)
    CampusDailyStats.objects.update(computed_at=now - REVISE_AFTER - datetime.timedelta(minutes=5))
    assert held() == [0, 1]

    with override_settings(TIME_ZONE="America/Los_Angeles"):
        recomputed = roll_up_recent_days(now=now)
        assert recomputed == [datetime.date(2026, 10, day) for day in range(13, 20)]
        assert held() == [0, 0]

        call_command("engage_rollup_stats", "--from", "2026-10-01", "--to", "2026-10-12")
        assert held() == [1, 0]


@pytest.mark.django_db
def test_backfill_command_fills_the_range(world: dict[str, Any]) -> None:
    """The management command rolls up each day in the inclusive range, and refuses bad ranges."""
    call_command("engage_rollup_stats", "--from", str(DAY), "--to", str(DAY))
    assert CampusDailyStats.objects.filter(date=DAY).exists()
    with pytest.raises(CommandError):
        call_command("engage_rollup_stats", "--from", str(DAY), "--to", str(timezone.localdate()))
    with pytest.raises(CommandError):
        call_command(
            "engage_rollup_stats", "--from", str(DAY + datetime.timedelta(days=1)), "--to", str(DAY)
        )
    with pytest.raises(CommandError):
        call_command("engage_rollup_stats", "--from", "2026-13-01", "--to", str(DAY))


def test_suppression_rule_hides_only_one_to_four() -> None:
    """Zero stays zero, one to four is suppressed, and five or more is shown."""
    assert suppress_small_count(0) == (0, False)
    assert suppress_small_count(1) == (None, True)
    assert suppress_small_count(4) == (None, True)
    assert suppress_small_count(5) == (5, False)


@pytest.mark.django_db(transaction=True)
def test_concurrent_rollups_of_one_day_leave_one_row(
    race: Callable[..., list[BaseException | None]], world: dict[str, Any]
) -> None:
    """Two workers rolling up the same day both succeed and leave one row each (PostgreSQL)."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL: the upsert race only shows under real row locking")
    outcomes = race(lambda: roll_up_day(DAY), lambda: roll_up_day(DAY))
    assert outcomes == [None, None]
    assert CampusDailyStats.objects.filter(date=DAY).count() == 1
    assert OrgDailyStats.objects.filter(date=DAY, organization=world["club_a"]).count() == 1
