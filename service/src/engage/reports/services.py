"""Daily rollups and the read-side queries behind the analytics and reporting screens.

Campus days are the days of ``settings.TIME_ZONE``. A day is the half-open interval from its
local midnight to the next one, so the filters never depend on database time-zone support.
Events count on their start day, and RSVPs and attendance count on the day of their event.

Check-ins by club are small-number suppressed in the campus report: a count from 1 to 4 is returned
as null, and so is the next smallest count when the total would give a small one away. Totals are
not suppressed, and neither are events by category, which count events and not people. Organization
reports show exact counts, because only campus staff and that organization's managers read them, and
those readers can already see each attendee in the organization's attendance export. Course spaces
leave out learners who opted out of course signals (``share_course_signals``), in the rollups and
in the live queries alike. A rollup keeps the choices as they were when it was last computed, and
days older than ``REVISE_DAYS`` are not recomputed.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.utils import timezone

from engage.connectors.models import Course
from engage.events.models import Event, RecordSource, Registration
from engage.organizations.models import STILL_IMPORTED, Membership, Organization

from .models import CampusDailyStats, OrgDailyStats

logger = logging.getLogger(__name__)

# How many complete days one worker pass may roll up. Older gaps need engage_rollup_stats.
ROLLUP_LOOKBACK_DAYS = 30
# Recent days are recomputed once their rollup is older than REVISE_AFTER, so a late check-in
# or a voided attendance reaches the reports. Older days are not recomputed.
REVISE_DAYS = 7
REVISE_AFTER = timedelta(hours=1)
SMALL_COUNT_THRESHOLD = 5
WEEKLY_AFTER_DAYS = 90
MAX_REPORT_DAYS = 366
TOP_CLUBS = 20
RECENT_EVENTS = 20

ORG_FIELDS = (
    "events_held",
    "rsvps",
    "attendances",
    "unique_attendees",
    "new_members",
    "active_members",
    "no_shows",
)
CAMPUS_FIELDS = (
    "events_held",
    "rsvps",
    "attendances",
    "unique_attendees",
    "first_time_attendees",
    "new_members",
    "active_members",
    "no_shows",
)
# Counts that add up across the days of a bucket. unique_attendees and active_members do not:
# they are computed over the whole range, or the last day of a bucket is used.
ADDITIVE_FLOWS = ("events_held", "rsvps", "attendances", "no_shows", "new_members")

ATTENDED = Q(attendance__checked_in_at__isnull=False, attendance__voided_at__isnull=True)


@dataclass(frozen=True)
class ReportWindow:
    """A requested date range, inclusive, with its end clamped to the last complete day.

    Attributes:
        start: First day of the range.
        end: Last day the reports use. It is never later than yesterday.
        granularity: ``"day"``, or ``"week"`` when the requested range is longer than 90 days.
    """

    start: date
    end: date
    granularity: str


def campus_day_bounds(day: date) -> tuple[datetime, datetime]:
    """Return the start and the exclusive end of one campus-local day.

    Args:
        day: The campus-local date.

    Returns:
        ``(start, end)`` as aware datetimes in ``settings.TIME_ZONE``.
    """
    zone = ZoneInfo(settings.TIME_ZONE)
    return (
        datetime.combine(day, time.min, tzinfo=zone),
        datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone),
    )


def complete_days_end(today: date | None = None) -> date:
    """Return the last complete campus day, which is yesterday.

    Args:
        today: The campus-local date. Defaults to today.

    Returns:
        The day before ``today``.
    """
    return (today or timezone.localdate()) - timedelta(days=1)


def suppress_small_count(count: int) -> tuple[int | None, bool]:
    """Apply the small-number rule to one count that could identify a student.

    Zero stays zero. A count from 1 to 4 becomes null and is flagged, so that the campus breakdown
    by club cannot single out a student. Nothing else uses this rule.

    Args:
        count: The count to test.

    Returns:
        ``(value, suppressed)``, where ``value`` is None when ``suppressed`` is True.
    """
    if 0 < count < SMALL_COUNT_THRESHOLD:
        return None, True
    return count, False


def _visible_learner_q(org_path: str, user_path: str) -> Q:
    """Keep club rows, and course-space rows whose learner has not opted out of course signals.

    Args:
        org_path: Lookup path from the row to its organization.
        user_path: Lookup path from the row to its user.

    Returns:
        A Q object for ``filter``.
    """
    return Q(**{f"{org_path}__kind": Organization.Kind.CLUB}) | Q(
        **{f"{user_path}__share_course_signals": True}
    )


def _countable_registrations() -> QuerySet[Registration]:
    """Return the RSVPs that every attendance count starts from.

    Returns:
        Registrations in REGISTERED status on published events, minus imported events and
        opted-out learners in course spaces.
    """
    return Registration.objects.filter(
        status=Registration.Status.REGISTERED,
        event__status=Event.Status.PUBLISHED,
        event__source=RecordSource.ENGAGE,
    ).filter(_visible_learner_q("event__organization", "user"))


def _counted_registrations(start: datetime, end: datetime) -> QuerySet[Registration]:
    """Return the countable registrations for events that start in a window.

    Args:
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        The filtered registrations.
    """
    return _countable_registrations().filter(event__starts_at__gte=start, event__starts_at__lt=end)


def _published_events_between(start: datetime, end: datetime) -> QuerySet[Event]:
    """Return the published events that start in a window, without imported ones.

    Args:
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        The events.
    """
    return Event.objects.filter(
        status=Event.Status.PUBLISHED,
        source=RecordSource.ENGAGE,
        starts_at__gte=start,
        starts_at__lt=end,
    )


def _imported_history(organization: Organization, start: datetime, end: datetime) -> dict[str, int]:
    """Count an organization's imported events and their attendance, which no other total has.

    Args:
        organization: The organization to report on.
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        The ``events`` and ``attendances`` counts.
    """
    events = Event.objects.filter(
        organization=organization,
        status=Event.Status.PUBLISHED,
        source=RecordSource.IMPORTED,
        starts_at__gte=start,
        starts_at__lt=end,
    )
    attendances = Registration.objects.filter(
        ATTENDED, event__in=events, status=Registration.Status.REGISTERED
    )
    return {"events": events.count(), "attendances": attendances.count()}


def _joined_within(start: datetime, end: datetime) -> Q:
    """Match memberships whose join in Engage falls in a window.

    The join date is the decision date, or the creation date when there was no decision. An
    imported member joined in another system, so an import never counts as new members. Someone who
    joined again in Engage does count.

    Args:
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        A Q object for ``filter``.
    """
    joined = Q(decision_at__gte=start, decision_at__lt=end) | Q(
        decision_at__isnull=True, created_at__gte=start, created_at__lt=end
    )
    return joined & ~STILL_IMPORTED


def _joined_before(end: datetime) -> Q:
    """Match memberships that had joined by the end of a window.

    Args:
        end: Exclusive window end.

    Returns:
        A Q object for ``filter``.
    """
    return Q(decision_at__lt=end) | Q(decision_at__isnull=True, created_at__lt=end)


def _membership_pool() -> QuerySet[Membership]:
    """Return active memberships of live accounts.

    Erased accounts and archived organizations are left out. The join date is matched with
    ``_joined_within`` or ``_joined_before``.

    Returns:
        The annotated memberships.
    """
    return (
        Membership.objects.filter(
            state=Membership.State.ACTIVE,
            user__deleted_at__isnull=True,
        )
        .exclude(organization__status=Organization.Status.ARCHIVED)
        .filter(_visible_learner_q("organization", "user"))
    )


def _org_day_counts(
    start: datetime, end: datetime, org_ids: Sequence[UUID]
) -> dict[UUID, dict[str, int]]:
    """Count one day's activity for each organization.

    Args:
        start: Start of the campus-local day.
        end: Exclusive end of the campus-local day.
        org_ids: Organizations to include. Each one gets a row, zeros included.

    Returns:
        A mapping from organization id to the ``ORG_FIELDS`` counts.
    """
    counts: dict[UUID, dict[str, int]] = {
        org_id: dict.fromkeys(ORG_FIELDS, 0) for org_id in org_ids
    }
    for event_row in (
        _published_events_between(start, end)
        .order_by()
        .values("organization_id")
        .annotate(n=Count("id"))
    ):
        if event_row["organization_id"] in counts:
            counts[event_row["organization_id"]]["events_held"] = event_row["n"]
    for reg_row in (
        _counted_registrations(start, end)
        .order_by()
        .values("event__organization_id")
        .annotate(
            rsvps=Count("id"),
            attendances=Count("id", filter=ATTENDED),
            unique_attendees=Count("user_id", filter=ATTENDED, distinct=True),
        )
    ):
        row_counts = counts.get(reg_row["event__organization_id"])
        if row_counts is None:
            continue
        row_counts["rsvps"] = reg_row["rsvps"]
        row_counts["attendances"] = reg_row["attendances"]
        row_counts["unique_attendees"] = reg_row["unique_attendees"]
    for member_row in (
        _membership_pool()
        .filter(_joined_within(start, end))
        .order_by()
        .values("organization_id")
        .annotate(n=Count("id"))
    ):
        if member_row["organization_id"] in counts:
            counts[member_row["organization_id"]]["new_members"] = member_row["n"]
    for member_row in (
        _membership_pool()
        .filter(_joined_before(end))
        .order_by()
        .values("organization_id")
        .annotate(n=Count("id"))
    ):
        if member_row["organization_id"] in counts:
            counts[member_row["organization_id"]]["active_members"] = member_row["n"]
    for row_counts in counts.values():
        row_counts["no_shows"] = row_counts["rsvps"] - row_counts["attendances"]
    return counts


def _campus_day_counts(start: datetime, end: datetime) -> dict[str, int]:
    """Count one day's campus-wide activity.

    Distinct people are counted across the whole campus, not summed per organization. Membership
    counts cover clubs only, because course enrolments would swamp them.

    Args:
        start: Start of the campus-local day.
        end: Exclusive end of the campus-local day.

    Returns:
        The ``CAMPUS_FIELDS`` counts.
    """
    regs = _counted_registrations(start, end)
    totals = regs.order_by().aggregate(
        rsvps=Count("id"),
        attendances=Count("id", filter=ATTENDED),
        unique_attendees=Count("user_id", filter=ATTENDED, distinct=True),
    )
    earlier_attendees = (
        _countable_registrations()
        .filter(event__starts_at__lt=start)
        .filter(ATTENDED)
        .order_by()
        .values("user_id")
    )
    first_time = (
        regs.filter(ATTENDED)
        .exclude(user_id__in=earlier_attendees)
        .order_by()
        .values("user_id")
        .distinct()
        .count()
    )
    club_memberships = _membership_pool().filter(organization__kind=Organization.Kind.CLUB)
    return {
        "events_held": _published_events_between(start, end).count(),
        "rsvps": totals["rsvps"],
        "attendances": totals["attendances"],
        "unique_attendees": totals["unique_attendees"],
        "first_time_attendees": first_time,
        "new_members": club_memberships.filter(_joined_within(start, end)).count(),
        "active_members": club_memberships.filter(_joined_before(end)).count(),
        "no_shows": totals["rsvps"] - totals["attendances"],
    }


@transaction.atomic
def roll_up_day(day: date) -> None:
    """Compute and store the rollups for one complete campus-local day.

    Both tables are upserted, so running it again for the same day updates the rows in place.
    The upsert takes no row lock, so two workers may roll up the same day at once.

    Args:
        day: The campus-local date to compute.
    """
    start, end = campus_day_bounds(day)
    org_ids = list(
        Organization.objects.exclude(status=Organization.Status.ARCHIVED).values_list(
            "pk", flat=True
        )
    )
    org_counts = _org_day_counts(start, end, org_ids)
    OrgDailyStats.objects.bulk_create(
        [
            OrgDailyStats(organization_id=org_id, date=day, **org_counts[org_id])
            for org_id in org_ids
        ],
        update_conflicts=True,
        unique_fields=["organization", "date"],
        update_fields=[*ORG_FIELDS, "computed_at"],
    )
    CampusDailyStats.objects.bulk_create(
        [CampusDailyStats(date=day, **_campus_day_counts(start, end))],
        update_conflicts=True,
        unique_fields=["date"],
        update_fields=[*CAMPUS_FIELDS, "computed_at"],
    )


def roll_up_recent_days(*, now: datetime | None = None) -> list[date]:
    """Roll up complete days that are missing, and recent days whose rollup has gone stale.

    The worker runs this on every loop, so a normal pass costs one indexed query. The pass starts
    the day after the newest rollup, or 30 days back when there is none, and does at most
    ``ROLLUP_LOOKBACK_DAYS`` days. Each day runs in its own transaction. A day that fails is logged
    by exception class and skipped, so the other days still run.

    Args:
        now: Reference time. Defaults to the current time.

    Returns:
        The days rolled up in this pass, oldest first.
    """
    moment = now or timezone.now()
    yesterday = complete_days_end(timezone.localdate(moment))
    recent = list(
        CampusDailyStats.objects.order_by("-date").values_list("date", "computed_at")[:REVISE_DAYS]
    )
    if recent:
        start = recent[0][0] + timedelta(days=1)
    else:
        start = yesterday - timedelta(days=ROLLUP_LOOKBACK_DAYS - 1)
    gap: list[date] = []
    day = start
    while day <= yesterday and len(gap) < ROLLUP_LOOKBACK_DAYS:
        gap.append(day)
        day += timedelta(days=1)
    revise_from = yesterday - timedelta(days=REVISE_DAYS - 1)
    stale_before = moment - REVISE_AFTER
    revise = [
        row_day
        for row_day, computed_at in recent
        if row_day >= revise_from and computed_at < stale_before
    ]
    done: list[date] = []
    for due_day in sorted(set(gap) | set(revise)):
        try:
            roll_up_day(due_day)
        except Exception as exc:
            logger.error("Rollup for one campus day failed (%s)", type(exc).__name__)
            logger.debug("Rollup traceback", exc_info=exc)
            continue
        done.append(due_day)
    return done


def report_window(
    start: date | None,
    end: date | None,
    *,
    today: date | None = None,
) -> ReportWindow:
    """Build the window for a report request.

    Args:
        start: Requested first day. Defaults to 29 days before ``end``.
        end: Requested last day. Defaults to yesterday.
        today: The campus-local date. Defaults to today.

    Returns:
        The window, with its end clamped to yesterday.

    Raises:
        ValueError: If the start is after the end, or the range is longer than the maximum.
    """
    last_complete = complete_days_end(today)
    requested_end = end or last_complete
    requested_start = start or (requested_end - timedelta(days=29))
    if requested_start > requested_end:
        raise ValueError("The start date must be on or before the end date.")
    span = (requested_end - requested_start).days + 1
    if span > MAX_REPORT_DAYS:
        raise ValueError(f"A report covers at most {MAX_REPORT_DAYS} days.")
    return ReportWindow(
        start=requested_start,
        end=min(requested_end, last_complete),
        granularity="week" if span > WEEKLY_AFTER_DAYS else "day",
    )


def _days_in(window: ReportWindow) -> list[date]:
    """List the days of a window, oldest first.

    Args:
        window: The window.

    Returns:
        Every day from start to end inclusive. The list is empty when start is after end.
    """
    days: list[date] = []
    day = window.start
    while day <= window.end:
        days.append(day)
        day += timedelta(days=1)
    return days


def _series(
    window: ReportWindow,
    rows_by_day: Mapping[date, Mapping[str, Any]],
    snapshot_fields: Sequence[str],
) -> list[dict[str, Any]]:
    """Build the time series for a window, one entry per day or per week.

    Flow counts add up across a bucket. Snapshot counts take the last available day of the
    bucket. A bucket with no rollup for any of its days is marked unavailable and its counts are
    null, so a gap is never shown as a zero.

    Args:
        window: The window.
        rows_by_day: Rollup values keyed by campus-local date.
        snapshot_fields: Counts that do not add up, such as membership totals.

    Returns:
        One dict per bucket, oldest first.
    """
    buckets: dict[date, dict[str, Any]] = {}
    for day in _days_in(window):
        key = day - timedelta(days=day.weekday()) if window.granularity == "week" else day
        bucket = buckets.setdefault(
            key,
            {
                "start": key,
                "available": False,
                **dict.fromkeys(ADDITIVE_FLOWS, None),
                **dict.fromkeys(snapshot_fields, None),
            },
        )
        row = rows_by_day.get(day)
        if row is None:
            continue
        if not bucket["available"]:
            for field in ADDITIVE_FLOWS:
                bucket[field] = 0
        bucket["available"] = True
        for field in ADDITIVE_FLOWS:
            bucket[field] += row[field]
        for field in snapshot_fields:
            bucket[field] = row[field]
    return list(buckets.values())


def _no_show_rate(rsvps: int, no_shows: int) -> float | None:
    """Return the share of RSVPs that did not check in.

    Args:
        rsvps: Number of RSVPs.
        no_shows: Number of RSVPs without a valid check-in.

    Returns:
        The rate rounded to three places, or None when there were no RSVPs.
    """
    if rsvps == 0:
        return None
    return round(no_shows / rsvps, 3)


def _missing_days(window: ReportWindow, present: Sequence[date]) -> int:
    """Count the days in a window that have no rollup.

    Args:
        window: The window.
        present: Dates that have a rollup row.

    Returns:
        The number of days in the window without one.
    """
    present_set = set(present)
    return sum(1 for day in _days_in(window) if day not in present_set)


def _total_gives_away(hidden: Sequence[int]) -> bool:
    """Decide whether the hidden counts can be worked out from the total.

    A reader can subtract the visible rows from the total, and knows that each hidden count is
    from 1 to 4. One hidden count is then exact. Several are exact when all are 1, or all are 4.

    Args:
        hidden: The true counts that are hidden, each from 1 to 4.

    Returns:
        True when subtracting the visible rows leaves only one possible answer.
    """
    if not hidden:
        return False
    fewest, most = len(hidden), len(hidden) * (SMALL_COUNT_THRESHOLD - 1)
    return len(hidden) == 1 or sum(hidden) in (fewest, most)


def _breakdown(rows: Sequence[tuple[str, int, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Turn (sort name, count, fields) triples into ranked, suppressed breakdown rows.

    Visible counts rank from largest to smallest. Hidden counts are listed by name instead, because
    their order would reveal which was larger. When the total would give the small counts away, the
    smallest visible count is hidden with them, and nothing marks it as the larger one. If no row
    is visible, there is nothing more to hide.

    Pass every row, and shorten the list afterwards. A row left out here is not protected.

    Args:
        rows: Triples of a name to sort by, the true count (1 or more), and the row's own fields.

    Returns:
        The rows, each with ``value`` (null when suppressed) and ``suppressed``.
    """
    shown: list[tuple[int, str, dict[str, Any]]] = []
    hidden: list[tuple[int, str, dict[str, Any]]] = []
    for name, count, fields in rows:
        _, suppressed = suppress_small_count(count)
        (hidden if suppressed else shown).append((count, name, fields))
    shown.sort(key=lambda item: (-item[0], item[1]))
    if shown and _total_gives_away([count for count, _, _ in hidden]):
        hidden.append(shown.pop())
    hidden.sort(key=lambda item: item[1])
    return [{**fields, "value": count, "suppressed": False} for count, _, fields in shown] + [
        {**fields, "value": None, "suppressed": True} for _, _, fields in hidden
    ]


def campus_report(window: ReportWindow, *, every_row: bool = False) -> dict[str, Any]:
    """Build the campus report for a window.

    Totals and the series come from the rollups. Unique people, clubs by activity and events by
    category are computed over the window directly.

    Args:
        window: The report window.
        every_row: List every active club, for a CSV. Otherwise the list stops at ``TOP_CLUBS``.

    Returns:
        A dict shaped like ``CampusReportSerializer``.
    """
    start, _ = campus_day_bounds(window.start)
    _, end = campus_day_bounds(window.end)
    rows = list(
        CampusDailyStats.objects.filter(date__gte=window.start, date__lte=window.end)
        .order_by("date")
        .values("date", *CAMPUS_FIELDS)
    )
    totals: dict[str, Any] = {
        field: sum(row[field] for row in rows)
        for field in ("events_held", "rsvps", "attendances", "no_shows", "first_time_attendees")
    }
    totals["new_members"] = sum(row["new_members"] for row in rows)
    totals["active_members"] = rows[-1]["active_members"] if rows else None
    totals["unique_attendees"] = (
        _counted_registrations(start, end).filter(ATTENDED).order_by().values("user_id").distinct()
    ).count()
    totals["no_show_rate"] = _no_show_rate(totals["rsvps"], totals["no_shows"])

    club_activity = (
        OrgDailyStats.objects.filter(
            date__gte=window.start,
            date__lte=window.end,
            organization__kind=Organization.Kind.CLUB,
        )
        .order_by()
        .values("organization_id", "organization__name")
        .annotate(attendances=Sum("attendances"))
        .filter(attendances__gt=0)
        .order_by("organization_id")
    )
    clubs = _breakdown(
        [
            (
                club["organization__name"],
                club["attendances"],
                {"organization_id": club["organization_id"], "name": club["organization__name"]},
            )
            for club in club_activity
        ]
    )
    for club in clubs:
        club["attendances"] = club.pop("value")
    category_labels = dict(Event.Category.choices)
    # Published events, not people, so these counts are never suppressed.
    categories = [
        {
            "category": row["category"],
            "label": category_labels.get(row["category"], "No category"),
            "events": row["n"],
            "suppressed": False,
        }
        for row in _published_events_between(start, end)
        .values("category")
        .annotate(n=Count("id"))
        .order_by("-n", "category")
    ]

    return {
        "start": window.start,
        "end": window.end,
        "granularity": window.granularity,
        "data_through": rows[-1]["date"] if rows else None,
        "days_missing": _missing_days(window, [row["date"] for row in rows]),
        "totals": totals,
        "series": _series(
            window,
            {row["date"]: row for row in rows},
            ("active_members",),
        ),
        "clubs_by_activity": clubs if every_row else clubs[:TOP_CLUBS],
        "events_by_category": categories,
    }


def organization_report(
    organization: Organization, window: ReportWindow, *, every_row: bool = False
) -> dict[str, Any]:
    """Build the report for one organization. A course space is an organization too.

    Args:
        organization: The organization to report on.
        window: The report window.
        every_row: List every event, for a CSV. Otherwise the list stops at ``RECENT_EVENTS``.

    Returns:
        A dict shaped like ``OrganizationReportSerializer``.
    """
    start, _ = campus_day_bounds(window.start)
    _, end = campus_day_bounds(window.end)
    rows = list(
        OrgDailyStats.objects.filter(
            organization=organization,
            date__gte=window.start,
            date__lte=window.end,
        )
        .order_by("date")
        .values("date", *ORG_FIELDS)
    )
    present_days = list(
        CampusDailyStats.objects.filter(date__gte=window.start, date__lte=window.end).values_list(
            "date", flat=True
        )
    )
    registrations = _counted_registrations(start, end).filter(event__organization=organization)
    per_user = (
        registrations.filter(ATTENDED)
        .order_by()
        .values("user_id")
        .annotate(n=Count("event_id", distinct=True))
    )
    totals: dict[str, Any] = {
        field: sum(row[field] for row in rows)
        for field in ("events_held", "rsvps", "attendances", "no_shows")
    }
    totals["no_show_rate"] = _no_show_rate(totals["rsvps"], totals["no_shows"])
    totals["unique_attendees"] = per_user.count()
    totals["repeat_attendees"] = per_user.filter(n__gte=2).count()

    events = (
        _published_events_between(start, end)
        .filter(organization=organization)
        .order_by("-starts_at", "id")
        .values("id", "title", "starts_at")
    )
    per_event = {
        row["event_id"]: row
        for row in registrations.order_by()
        .values("event_id")
        .annotate(rsvps=Count("id"), attendances=Count("id", filter=ATTENDED))
    }
    event_rows = []
    for event in events if every_row else events[:RECENT_EVENTS]:
        counts = per_event.get(event["id"], {"rsvps": 0, "attendances": 0})
        event_rows.append(
            {
                "event_id": event["id"],
                "title": event["title"],
                "starts_at": event["starts_at"],
                "rsvps": counts["rsvps"],
                "attendances": counts["attendances"],
            }
        )

    return {
        "organization": {
            "id": organization.pk,
            "name": organization.name,
            "slug": organization.slug,
            "kind": organization.kind,
        },
        "start": window.start,
        "end": window.end,
        "granularity": window.granularity,
        "data_through": rows[-1]["date"] if rows else None,
        "days_missing": _missing_days(window, present_days),
        "totals": totals,
        "imported_history": _imported_history(organization, start, end),
        "series": _series(window, {row["date"]: row for row in rows}, ("active_members",)),
        "events": event_rows,
    }


def course_attendance_summary(course: Course) -> QuerySet[Event]:
    """Count registrations and check-ins for each published event in a course space.

    These are the numbers on the event rosters, so learners who opted out of course signals count
    here. ``organization_report`` leaves them out. Group spaces are separate organizations, so
    their events are not listed.

    Args:
        course: The course. One without a space has no events.

    Returns:
        The events, soonest first, with ``registered_count`` and ``attended_count``.
    """
    return (
        Event.objects.filter(organization__course=course, status=Event.Status.PUBLISHED)
        .annotate(
            registered_count=Count(
                "registrations",
                filter=Q(registrations__status=Registration.Status.REGISTERED),
                distinct=True,
            ),
            attended_count=Count(
                "registrations__attendance",
                filter=Q(
                    registrations__status=Registration.Status.REGISTERED,
                    registrations__attendance__checked_in_at__isnull=False,
                    registrations__attendance__voided_at__isnull=True,
                ),
                distinct=True,
            ),
        )
        .order_by("starts_at", "title", "id")
    )


CAMPUS_CSV_TABLES = ("series", "clubs", "categories")
ORGANIZATION_CSV_TABLES = ("series", "events")
# Not "<5": a larger count is hidden too when the total would give a small one away.
SUPPRESSED_CELL = "Hidden"
_SERIES_COLUMNS = (
    "start",
    "available",
    "events_held",
    "rsvps",
    "attendances",
    "no_shows",
    "new_members",
    "active_members",
)


def _series_rows(series: Sequence[Mapping[str, Any]]) -> list[list[Any]]:
    """Render series buckets as CSV rows. A null count becomes an empty cell.

    Args:
        series: Buckets built by ``_series``.

    Returns:
        One row per bucket, in ``_SERIES_COLUMNS`` order.
    """
    rows: list[list[Any]] = []
    for point in series:
        rows.append(
            [
                point["start"].isoformat(),
                "true" if point["available"] else "false",
                *["" if point[field] is None else point[field] for field in _SERIES_COLUMNS[2:]],
            ]
        )
    return rows


def _count_cell(value: int | None, suppressed: bool) -> str | int:
    """Return a count for a CSV cell: ``Hidden`` when suppressed, an empty cell when missing.

    Args:
        value: The count, or None.
        suppressed: Whether the count was withheld under the small-number rule.

    Returns:
        The count or the marker.
    """
    if suppressed:
        return SUPPRESSED_CELL
    return "" if value is None else value


def campus_csv_table(report: Mapping[str, Any], table: str) -> tuple[list[str], list[list[Any]]]:
    """Return one table of the campus report as CSV columns and rows.

    Args:
        report: The dict built by ``campus_report``.
        table: One of ``CAMPUS_CSV_TABLES``.

    Returns:
        ``(columns, rows)``.

    Raises:
        ValueError: If the table name is unknown.
    """
    if table == "series":
        return list(_SERIES_COLUMNS), _series_rows(report["series"])
    if table == "clubs":
        return ["organization", "attendances"], [
            [club["name"], _count_cell(club["attendances"], club["suppressed"])]
            for club in report["clubs_by_activity"]
        ]
    if table == "categories":
        return ["category", "events"], [
            [row["label"], row["events"]] for row in report["events_by_category"]
        ]
    raise ValueError(f"Unknown campus table: {table}")


def organization_csv_table(
    report: Mapping[str, Any], table: str
) -> tuple[list[str], list[list[Any]]]:
    """Return one table of an organization report as CSV columns and rows.

    Args:
        report: The dict built by ``organization_report``.
        table: One of ``ORGANIZATION_CSV_TABLES``.

    Returns:
        ``(columns, rows)``.

    Raises:
        ValueError: If the table name is unknown.
    """
    if table == "series":
        return list(_SERIES_COLUMNS), _series_rows(report["series"])
    if table == "events":
        return ["event_id", "title", "starts_at", "rsvps", "attendances"], [
            [
                str(event["event_id"]),
                event["title"],
                event["starts_at"].isoformat(),
                event["rsvps"],
                event["attendances"],
            ]
            for event in report["events"]
        ]
    raise ValueError(f"Unknown organization table: {table}")
