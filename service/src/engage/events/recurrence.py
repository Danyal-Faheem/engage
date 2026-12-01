"""Recurrence rules for event series: a strict RFC 5545 subset, expansion and summaries.

Rules are parsed here by hand instead of with ``dateutil.rrule.rrulestr``, which would also accept
keys such as ``DTSTART`` or ``EXDATE``. Expansion works on naive wall-clock times in the series'
own time zone, and each wall time is localised afterwards, so a weekly 6 pm stays at 6 pm across a
DST change.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from dateutil.rrule import DAILY, MONTHLY, WEEKLY, rrule

# Hard cap on the occurrences one rule may produce, counted over the whole series.
MAX_OCCURRENCES = 200
# A series is materialised this far ahead: 52 upcoming occurrences or 6 months, whichever is first.
HORIZON_OCCURRENCES = 52
HORIZON_MONTHS = 6
MAX_INTERVAL = 52
# Monthly repeats use days that exist in every month, so no occurrence is silently skipped.
MONTHLY_MAX_DAY = 28

# dateutil's frequency codes, typed as the literals its rrule constructor accepts.
_FreqCode = Literal[0, 1, 2, 3, 4, 5, 6]
FREQUENCIES: dict[str, _FreqCode] = {"DAILY": DAILY, "WEEKLY": WEEKLY, "MONTHLY": MONTHLY}
WEEKDAY_INDEX: dict[str, int] = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
WEEKDAY_NAMES: dict[str, str] = {
    "MO": "Monday",
    "TU": "Tuesday",
    "WE": "Wednesday",
    "TH": "Thursday",
    "FR": "Friday",
    "SA": "Saturday",
    "SU": "Sunday",
}
_SUPPORTED_KEYS = frozenset({"FREQ", "INTERVAL", "BYDAY", "COUNT", "UNTIL"})
_UNTIL_PATTERN = re.compile(r"^([0-9]{8})(?:T([0-9]{6}))?$")


class RecurrenceError(ValueError):
    """A rule outside the supported subset, or one that cannot produce a valid series."""


@dataclass(frozen=True)
class SeriesRule:
    """A parsed, validated recurrence rule.

    Attributes:
        freq: ``DAILY``, ``WEEKLY`` or ``MONTHLY``.
        interval: Every how many periods, from 1 to ``MAX_INTERVAL``.
        byday: Two-letter weekday codes for a weekly rule, in calendar order. Empty otherwise.
        count: Number of occurrences, or None when the rule ends on ``until``.
        until: Last allowed wall-clock time in the series' zone, inclusive, or None.
    """

    freq: str
    interval: int = 1
    byday: tuple[str, ...] = ()
    count: int | None = None
    until: datetime | None = None

    def __str__(self) -> str:
        """Return the canonical RFC 5545 text of the rule.

        Returns:
            The rule with keys in a fixed order, as stored on the series.
        """
        parts = [f"FREQ={self.freq}", f"INTERVAL={self.interval}"]
        if self.byday:
            parts.append(f"BYDAY={','.join(self.byday)}")
        if self.count is not None:
            parts.append(f"COUNT={self.count}")
        if self.until is not None:
            parts.append(f"UNTIL={self.until.strftime('%Y%m%dT%H%M%S')}")
        return ";".join(parts)


def _parse_until(value: str) -> datetime:
    """Read an UNTIL value: a local date (end of that day) or a local date-time.

    Args:
        value: ``YYYYMMDD`` or ``YYYYMMDDTHHMMSS``. It is never UTC.

    Returns:
        The naive wall-clock time the rule ends on.

    Raises:
        RecurrenceError: If the value is not a real date or time.
    """
    match = _UNTIL_PATTERN.match(value)
    if match is None:
        raise RecurrenceError("UNTIL must be a date such as 20270331.")
    date_part, time_part = match.group(1), match.group(2)
    try:
        day = datetime.strptime(date_part, "%Y%m%d")
        if time_part is None:
            return day.replace(hour=23, minute=59, second=59)
        return day.replace(
            hour=int(time_part[0:2]),
            minute=int(time_part[2:4]),
            second=int(time_part[4:6]),
        )
    except ValueError as exc:
        raise RecurrenceError("UNTIL must be a real date.") from exc


def _parse_byday(value: str) -> tuple[str, ...]:
    """Read a BYDAY list of plain weekday codes.

    Args:
        value: Comma-separated codes such as ``TU`` or ``MO,WE``. Ordinals are refused.

    Returns:
        The codes, unique and in calendar order.

    Raises:
        RecurrenceError: If a code is unknown, repeated or carries an ordinal.
    """
    codes = [code.strip() for code in value.split(",")]
    if any(code not in WEEKDAY_INDEX for code in codes):
        raise RecurrenceError("BYDAY must list weekday codes MO, TU, WE, TH, FR, SA or SU.")
    if len(set(codes)) != len(codes):
        raise RecurrenceError("BYDAY must not repeat a weekday.")
    return tuple(sorted(codes, key=WEEKDAY_INDEX.__getitem__))


def _parse_int(name: str, value: str, low: int, high: int) -> int:
    """Read an integer rule part inside an inclusive range.

    Args:
        name: Rule key, for the error message.
        value: Raw text.
        low: Smallest allowed value.
        high: Largest allowed value.

    Returns:
        The parsed integer.

    Raises:
        RecurrenceError: If the text is not a whole number in range.
    """
    if not re.fullmatch(r"[0-9]+", value) or not low <= int(value) <= high:
        raise RecurrenceError(f"{name} must be a whole number from {low} to {high}.")
    return int(value)


def parse_rule(text: str) -> SeriesRule:
    """Parse and validate a rule string from the supported subset.

    Args:
        text: Rule such as ``FREQ=WEEKLY;BYDAY=TU;COUNT=10``. Keys may be in any order.

    Returns:
        The validated rule.

    Raises:
        RecurrenceError: If the text uses an unsupported key, repeats a key, leaves out a
            required part, or sets both COUNT and UNTIL.
    """
    raw = text.strip().upper()
    if not raw:
        raise RecurrenceError("Choose how the event repeats.")
    fields: dict[str, str] = {}
    for part in raw.split(";"):
        key, sep, value = part.partition("=")
        if not sep or not value:
            raise RecurrenceError("The repeat rule is not in the form FREQ=WEEKLY;BYDAY=TU.")
        if key not in _SUPPORTED_KEYS:
            raise RecurrenceError(f"The repeat rule cannot use {key}.")
        if key in fields:
            raise RecurrenceError(f"The repeat rule repeats {key}.")
        fields[key] = value

    freq = fields.get("FREQ", "")
    if freq not in FREQUENCIES:
        raise RecurrenceError("Repeat daily, weekly or monthly.")
    if "COUNT" not in fields and "UNTIL" not in fields:
        raise RecurrenceError("End the repeat after a number of times or on a date.")
    if "COUNT" in fields and "UNTIL" in fields:
        raise RecurrenceError("End the repeat after a number of times or on a date, not both.")
    interval = 1
    if "INTERVAL" in fields:
        interval = _parse_int("INTERVAL", fields["INTERVAL"], 1, MAX_INTERVAL)
    byday: tuple[str, ...] = ()
    if freq == "WEEKLY":
        if "BYDAY" not in fields:
            raise RecurrenceError("A weekly repeat needs at least one weekday.")
        byday = _parse_byday(fields["BYDAY"])
    elif "BYDAY" in fields:
        raise RecurrenceError("Only a weekly repeat can choose weekdays.")
    count = None
    until = None
    if "COUNT" in fields:
        count = _parse_int("COUNT", fields["COUNT"], 1, MAX_OCCURRENCES)
    else:
        until = _parse_until(fields["UNTIL"])
    return SeriesRule(freq=freq, interval=interval, byday=byday, count=count, until=until)


def check_start(rule: SeriesRule, start_local: datetime) -> None:
    """Refuse a start that makes the rule's pattern unclear.

    Args:
        rule: The parsed rule.
        start_local: The first occurrence's wall-clock start.

    Raises:
        RecurrenceError: For a monthly repeat that starts after day 28 of the month.
    """
    if rule.freq == "MONTHLY" and start_local.day > MONTHLY_MAX_DAY:
        raise RecurrenceError("A monthly repeat must start on day 1 to 28 of the month.")


def local_occurrences(rule: SeriesRule, start_local: datetime) -> list[datetime]:
    """Expand a rule into naive wall-clock start times, in order.

    Args:
        rule: The parsed rule.
        start_local: The first occurrence's naive wall-clock start, in the series' zone.

    Returns:
        Every wall-clock start the rule produces, never more than ``MAX_OCCURRENCES``.

    Raises:
        RecurrenceError: If the rule produces more than ``MAX_OCCURRENCES`` occurrences.
    """
    anchor = start_local.replace(microsecond=0, tzinfo=None, fold=0)
    walked = rrule(
        FREQUENCIES[rule.freq],
        dtstart=anchor,
        interval=rule.interval,
        byweekday=[WEEKDAY_INDEX[code] for code in rule.byday] or None,
        count=rule.count,
        until=rule.until,
    )
    found = list(itertools.islice(walked, MAX_OCCURRENCES + 1))
    if len(found) > MAX_OCCURRENCES:
        raise RecurrenceError(
            f"This repeats more than {MAX_OCCURRENCES} times. Choose fewer dates or an earlier end."
        )
    return found


def to_instant(local: datetime, zone: ZoneInfo) -> datetime:
    """Localise a wall-clock time in a zone and return it as a UTC instant.

    Times inside a spring-forward gap take the offset in force before the change, so they move
    forward an hour. Ambiguous times in a fall-back overlap take the first offset.

    Args:
        local: Naive wall-clock time.
        zone: The series' time zone.

    Returns:
        The aware UTC instant.
    """
    return local.replace(tzinfo=zone, fold=0).astimezone(UTC)


def to_local(instant: datetime, zone: ZoneInfo) -> datetime:
    """Return the naive wall-clock time of a UTC instant in a zone.

    Args:
        instant: Aware datetime.
        zone: Target time zone.

    Returns:
        The naive wall-clock time, with fold cleared.
    """
    return instant.astimezone(zone).replace(tzinfo=None, fold=0)


def upcoming_horizon(instants: Sequence[datetime], now: datetime) -> datetime | None:
    """Find where materialisation should stop: 52 upcoming occurrences or 6 months, first.

    Args:
        instants: Every UTC instant the rule produces, in order.
        now: Current time, as an aware datetime.

    Returns:
        The latest instant to materialise, or None when no occurrence starts at or after now.
    """
    upcoming = [instant for instant in instants if instant >= now]
    if not upcoming:
        return None
    by_count = upcoming[min(len(upcoming), HORIZON_OCCURRENCES) - 1]
    by_months = now + relativedelta(months=HORIZON_MONTHS)
    return min(by_count, by_months)


def _clock(moment: datetime) -> tuple[str, str]:
    """Format a wall-clock time as ``6`` or ``6:30`` and its am or pm marker.

    Args:
        moment: Wall-clock time.

    Returns:
        Hour text with minutes when they are not zero, and the lower-case marker.
    """
    hour = moment.hour % 12 or 12
    marker = "am" if moment.hour < 12 else "pm"
    text = f"{hour}:{moment.minute:02d}" if moment.minute else str(hour)
    return text, marker


def _time_range(start_local: datetime, duration: timedelta) -> str:
    """Format the start and end of an occurrence, such as ``6–7 pm``.

    Args:
        start_local: Wall-clock start.
        duration: Length of one occurrence.

    Returns:
        A range with one marker when both ends share it, otherwise each end is marked.
    """
    start_text, start_marker = _clock(start_local)
    end_text, end_marker = _clock(start_local + duration)
    if start_marker == end_marker:
        return f"{start_text}–{end_text} {end_marker}"
    return f"{start_text} {start_marker}–{end_text} {end_marker}"


def _weekday_list(codes: tuple[str, ...]) -> str:
    """Join weekday names as ``Monday``, ``Monday and Friday`` or a longer list.

    Args:
        codes: Two-letter weekday codes.

    Returns:
        English list of weekday names.
    """
    names = [WEEKDAY_NAMES[code] for code in codes]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def summarise(rule: SeriesRule, start_local: datetime, duration: timedelta) -> str:
    """Describe a series in plain words, such as ``Every Tuesday, 6–7 pm``.

    Args:
        rule: The parsed rule.
        start_local: The series' first wall-clock start, in its zone.
        duration: Length of one occurrence.

    Returns:
        One sentence fragment naming the pattern and the time of day.
    """
    if rule.freq == "DAILY":
        pattern = "Every day" if rule.interval == 1 else f"Every {rule.interval} days"
    elif rule.freq == "WEEKLY":
        days = _weekday_list(rule.byday)
        pattern = (
            f"Every {days}" if rule.interval == 1 else f"Every {rule.interval} weeks on {days}"
        )
    else:
        day = start_local.day
        pattern = (
            f"Monthly on day {day}"
            if rule.interval == 1
            else f"Every {rule.interval} months on day {day}"
        )
    return f"{pattern}, {_time_range(start_local, duration)}"
