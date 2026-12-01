"""Unit tests for the recurrence subset: parsing, DST-safe expansion, horizon and summaries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from dateutil.relativedelta import relativedelta

from engage.events.recurrence import (
    MAX_OCCURRENCES,
    RecurrenceError,
    check_start,
    local_occurrences,
    parse_rule,
    summarise,
    to_instant,
    to_local,
    upcoming_horizon,
)

NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")


def _instants(rule_text: str, start: datetime, zone: ZoneInfo) -> list[datetime]:
    """Expand a rule the way the services do: wall clock first, then localise each occurrence.

    Args:
        rule_text: The repeat rule.
        start: Naive wall-clock start.
        zone: The series' zone.

    Returns:
        The UTC instants.
    """
    return [to_instant(local, zone) for local in local_occurrences(parse_rule(rule_text), start)]


def test_canonical_text_orders_keys_and_fills_the_default_interval() -> None:
    rule = parse_rule("count=5;byday=tu,mo;freq=weekly")

    assert str(rule) == "FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,TU;COUNT=5"
    assert parse_rule(str(rule)) == rule


@pytest.mark.parametrize(
    "text",
    [
        "FREQ=WEEKLY;BYDAY=TU;COUNT=5;DTSTART=20270101T000000",
        "FREQ=WEEKLY;BYDAY=TU;COUNT=5;EXDATE=20270309",
        "FREQ=WEEKLY;BYDAY=TU;COUNT=5;RDATE=20270309",
        "FREQ=MONTHLY;BYMONTHDAY=3;COUNT=5",
        "FREQ=MONTHLY;BYSETPOS=1;COUNT=5",
        "FREQ=WEEKLY;BYDAY=TU;WKST=SU;COUNT=5",
        "FREQ=YEARLY;COUNT=2",
        "FREQ=WEEKLY;BYDAY=1TU;COUNT=2",
        "FREQ=WEEKLY;BYDAY=XX;COUNT=2",
        "FREQ=WEEKLY;BYDAY=TU;BYDAY=WE;COUNT=2",
        "FREQ=DAILY;COUNT=3;COUNT=4",
        "FREQ=DAILY;COUNT=",
        "FREQ=DAILY;COUNT",
        "",
    ],
)
def test_keys_outside_the_subset_are_refused(text: str) -> None:
    with pytest.raises(RecurrenceError):
        parse_rule(text)


def test_a_rule_needs_exactly_one_end() -> None:
    with pytest.raises(RecurrenceError, match="after a number of times or on a date"):
        parse_rule("FREQ=DAILY")
    with pytest.raises(RecurrenceError, match="not both"):
        parse_rule("FREQ=DAILY;COUNT=3;UNTIL=20270101")


def test_weekly_needs_weekdays_and_other_frequencies_refuse_them() -> None:
    with pytest.raises(RecurrenceError, match="at least one weekday"):
        parse_rule("FREQ=WEEKLY;COUNT=3")
    with pytest.raises(RecurrenceError, match="Only a weekly repeat"):
        parse_rule("FREQ=DAILY;BYDAY=MO;COUNT=3")


@pytest.mark.parametrize(
    "text",
    [
        "FREQ=DAILY;COUNT=0",
        "FREQ=DAILY;COUNT=201",
        "FREQ=DAILY;INTERVAL=0;COUNT=2",
        "FREQ=DAILY;INTERVAL=53;COUNT=2",
        "FREQ=DAILY;UNTIL=20270231",
        "FREQ=DAILY;UNTIL=20270301T000000Z",
    ],
)
def test_counts_intervals_and_until_values_are_bounded(text: str) -> None:
    with pytest.raises(RecurrenceError):
        parse_rule(text)


def test_until_without_a_time_means_the_end_of_that_local_day() -> None:
    rule = parse_rule("FREQ=WEEKLY;BYDAY=TU;UNTIL=20270316")

    assert rule.until == datetime(2027, 3, 16, 23, 59, 59)
    assert str(rule) == "FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;UNTIL=20270316T235959"


def test_count_and_until_both_bound_the_expansion() -> None:
    start = datetime(2027, 3, 2, 18, 0)

    counted = local_occurrences(parse_rule("FREQ=WEEKLY;BYDAY=TU;COUNT=3"), start)
    ended_inclusive = local_occurrences(parse_rule("FREQ=WEEKLY;BYDAY=TU;UNTIL=20270316"), start)
    ended_before = local_occurrences(parse_rule("FREQ=WEEKLY;BYDAY=TU;UNTIL=20270315"), start)

    assert counted == [datetime(2027, 3, d, 18) for d in (2, 9, 16)]
    assert ended_inclusive == counted
    assert ended_before == counted[:2]


def test_new_york_weekly_time_stays_on_the_wall_clock_across_spring_forward() -> None:
    # DST starts in New York on 14 March 2027: 18:00 is 23:00 UTC before, 22:00 UTC after.
    instants = _instants("FREQ=WEEKLY;BYDAY=TU;COUNT=4", datetime(2027, 3, 2, 18), NEW_YORK)

    assert [i.astimezone(NEW_YORK).hour for i in instants] == [18, 18, 18, 18]
    assert [i.hour for i in instants] == [23, 23, 22, 22]


def test_new_york_weekly_time_stays_on_the_wall_clock_across_fall_back() -> None:
    # DST ends in New York on 7 November 2027: 18:00 is 22:00 UTC before, 23:00 UTC after.
    instants = _instants("FREQ=WEEKLY;BYDAY=TU;COUNT=2", datetime(2027, 11, 2, 18), NEW_YORK)

    assert [i.astimezone(NEW_YORK).hour for i in instants] == [18, 18]
    assert [i.hour for i in instants] == [22, 23]


def test_london_weekly_time_stays_on_the_wall_clock_across_spring_forward() -> None:
    # British Summer Time starts on 28 March 2027: 19:00 is 19:00 UTC before, 18:00 UTC after.
    instants = _instants("FREQ=WEEKLY;BYDAY=TH;COUNT=3", datetime(2027, 3, 25, 19), LONDON)

    assert [i.astimezone(LONDON).hour for i in instants] == [19, 19, 19]
    assert [i.hour for i in instants] == [19, 18, 18]


def test_daily_rule_keeps_its_wall_clock_on_both_sides_of_a_change() -> None:
    instants = _instants("FREQ=DAILY;COUNT=10", datetime(2027, 3, 12, 9), NEW_YORK)

    assert {i.astimezone(NEW_YORK).hour for i in instants} == {9}
    assert len({i.hour for i in instants}) == 2  # 14 UTC before the change, 13 UTC after


def test_monthly_repeat_must_start_on_a_day_that_exists_every_month() -> None:
    check_start(parse_rule("FREQ=MONTHLY;COUNT=3"), datetime(2027, 1, 28, 9))
    with pytest.raises(RecurrenceError, match="day 1 to 28"):
        check_start(parse_rule("FREQ=MONTHLY;COUNT=3"), datetime(2027, 1, 29, 9))


def test_expansion_refuses_more_occurrences_than_the_cap() -> None:
    with pytest.raises(RecurrenceError, match="more than 200 times"):
        local_occurrences(parse_rule("FREQ=DAILY;UNTIL=20991231"), datetime(2027, 1, 1, 9))


def test_exactly_the_cap_is_allowed() -> None:
    occurrences = local_occurrences(
        parse_rule(f"FREQ=DAILY;COUNT={MAX_OCCURRENCES}"), datetime(2027, 1, 1, 9)
    )

    assert len(occurrences) == MAX_OCCURRENCES


def test_daily_series_horizon_is_the_52nd_upcoming_occurrence() -> None:
    now = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    instants = _instants("FREQ=DAILY;COUNT=200", datetime(2027, 1, 2, 9), NEW_YORK)

    limit = upcoming_horizon(instants, now)

    assert limit == instants[51]
    assert limit < now + relativedelta(months=6)


def test_weekly_series_horizon_is_six_months_when_that_comes_first() -> None:
    now = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    instants = _instants("FREQ=WEEKLY;BYDAY=TU;COUNT=200", datetime(2027, 1, 5, 18), NEW_YORK)

    limit = upcoming_horizon(instants, now)

    assert limit == now + relativedelta(months=6)
    materialised = [i for i in instants if i <= limit]
    assert 25 <= len(materialised) <= 27


def test_horizon_is_empty_when_every_occurrence_has_started() -> None:
    instants = _instants("FREQ=DAILY;COUNT=3", datetime(2027, 1, 2, 9), NEW_YORK)

    assert upcoming_horizon(instants, instants[-1] + timedelta(days=1)) is None


@pytest.mark.parametrize(
    ("rule_text", "start", "duration", "expected"),
    [
        (
            "FREQ=WEEKLY;BYDAY=TU;COUNT=3",
            datetime(2027, 3, 2, 18),
            timedelta(hours=1),
            "Every Tuesday, 6–7 pm",
        ),
        (
            "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO;COUNT=3",
            datetime(2027, 3, 1, 18, 30),
            timedelta(minutes=90),
            "Every 2 weeks on Monday, 6:30–8 pm",
        ),
        (
            "FREQ=MONTHLY;COUNT=3",
            datetime(2027, 3, 3, 11),
            timedelta(hours=2),
            "Monthly on day 3, 11 am–1 pm",
        ),
        ("FREQ=DAILY;COUNT=3", datetime(2027, 3, 3, 9), timedelta(hours=1), "Every day, 9–10 am"),
        (
            "FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=3",
            datetime(2027, 3, 1, 12),
            timedelta(hours=1),
            "Every Monday, Wednesday and Friday, 12–1 pm",
        ),
        (
            "FREQ=DAILY;INTERVAL=3;COUNT=3",
            datetime(2027, 3, 3, 23),
            timedelta(hours=2),
            "Every 3 days, 11 pm–1 am",
        ),
    ],
)
def test_summary_describes_the_pattern_in_plain_words(
    rule_text: str, start: datetime, duration: timedelta, expected: str
) -> None:
    assert summarise(parse_rule(rule_text), start, duration) == expected


def test_wall_clock_round_trip_is_exact_for_the_first_occurrence() -> None:
    instant = datetime(2027, 3, 2, 23, 0, tzinfo=UTC)

    assert to_local(instant, NEW_YORK) == datetime(2027, 3, 2, 18, 0)
    assert to_instant(to_local(instant, NEW_YORK), NEW_YORK) == instant
