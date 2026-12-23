"""Post-event feedback: who may rate an event, saving a rating, and the officer summary.

Lock order is the app's usual one: the student's User row first (through ``lock_user_for_write``),
then the Event row. Officers never see who rated; they see counts, an average, a distribution and
the comments, sorted so that their order says nothing about who sent them or when.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypedDict

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Avg, Count, F, Q, QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.events.models import Attendance, Event, EventHost, RecordSource
from engage.events.services import can_manage_event
from engage.organizations.models import Membership, Organization
from engage.reports.services import SMALL_COUNT_THRESHOLD

from .models import COMMENT_MAX, EventFeedback

FEEDBACK_WINDOW = timedelta(days=14)
MIN_RESPONSES_SHOWN = SMALL_COUNT_THRESHOLD
RATING_MIN = 1
RATING_MAX = 5
_CLOSED_REFUSAL = "This account is closed. Erased or inactive users cannot send feedback."
_WINDOW_REFUSAL = "Feedback is open for 14 days after the event, for people who checked in."
_OFFICER_REFUSAL = "Officers of the hosting or co-hosting club cannot rate its events."
_RESULTS_REFUSAL = "Feedback results appear once the event has ended."


@dataclass(frozen=True)
class FeedbackStatus:
    """What a student may do about feedback on one event.

    Attributes:
        can_give: True while the student may send or change feedback.
        closes_at: When the 14-day window closes.
        rating: The student's rating, or None when they have not rated.
        comment: The student's comment, or an empty string.
    """

    can_give: bool
    closes_at: datetime
    rating: int | None
    comment: str


class FeedbackSummary(TypedDict):
    """The officer view of one event's feedback. Keys are None below the threshold."""

    response_count: int
    minimum_shown: int
    average: float | None
    distribution: dict[str, int] | None
    comments: list[str] | None


def _closes_at(event: Event) -> datetime:
    """Return when feedback on this event stops being accepted.

    Args:
        event: The event.

    Returns:
        The end of the event plus the feedback window.
    """
    return event.ends_at + FEEDBACK_WINDOW


def _rateable_events(user: User) -> QuerySet[Event]:
    """Return the events a person attended, as far as feedback is concerned.

    A check-in counts unless it was voided before the event ended. That is the end the event has
    now: an officer who moves it past an earlier void takes the check-in away. Someone who has
    already answered keeps the event even then. Their answer stays in the results, so they can
    still read it, and change it while feedback is open.

    Args:
        user: The student.

    Returns:
        QuerySet of the events with a counting check-in or an answer of the person.
    """
    check_ins = Attendance.objects.filter(
        Q(voided_at__isnull=True) | Q(voided_at__gte=F("registration__event__ends_at")),
        registration__user=user,
        checked_in_at__isnull=False,
    )
    answers = EventFeedback.objects.filter(user=user)
    return Event.objects.filter(
        Q(pk__in=check_ins.values("registration__event_id")) | Q(pk__in=answers.values("event_id"))
    )


def attended_events(user: User) -> QuerySet[Event]:
    """Return the events a person may read and send their own feedback on, hidden or not.

    The audience and the member list do not matter here. Officers can change both after the event,
    and the people who attended it can still rate it. Events of an archived club stay closed to
    everyone.

    Args:
        user: The signed-in student.

    Returns:
        QuerySet of the events of active clubs that the person attended.
    """
    return _rateable_events(user).filter(organization__status=Organization.Status.ACTIVE)


def _officer_user_ids(event: Event) -> QuerySet[Any]:
    """List the users who run an event as officers: of the host club or an active co-host club.

    A co-host added once the event has ended does not count: its officers attended as students, so
    they may rate the event. Staff who hold no officer seat are not listed. Erased and deactivated
    accounts are left out.

    Args:
        event: The event.

    Returns:
        A values queryset of user ids, for use inside other filters.
    """
    co_hosts = EventHost.objects.filter(
        event=event,
        created_at__lt=event.ends_at,
        organization__status=Organization.Status.ACTIVE,
    ).values("organization_id")
    return (
        Membership.objects.filter(
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            user__is_active=True,
            user__deleted_at__isnull=True,
        )
        .filter(Q(organization_id=event.organization_id) | Q(organization_id__in=co_hosts))
        .values("user_id")
    )


def _eligible(user: User, event: Event, now: datetime) -> bool:
    """Decide whether a student may send feedback on an event right now.

    Args:
        user: The student.
        event: The event, as read under the caller's lock.
        now: The current time.

    Returns:
        True when the event is published, the window is open, the account is open, the student
        attended the event and does not run it as an officer. Staff who are not officers of the
        event may give feedback. An imported event never takes feedback.
    """
    if event.status != Event.Status.PUBLISHED or event.source == RecordSource.IMPORTED:
        return False
    if not (event.ends_at <= now < _closes_at(event)):
        return False
    if not user.is_active or user.deleted_at is not None:
        return False
    if _officer_user_ids(event).filter(user_id=user.pk).exists():
        return False
    return _rateable_events(user).filter(pk=event.pk).exists()


def feedback_status(user: User, event: Event) -> FeedbackStatus:
    """Return the student's feedback state for an event: whether they can send, and what they sent.

    Args:
        user: The signed-in student.
        event: The event, which the caller has already checked the student may ask about.

    Returns:
        The FeedbackStatus for the student.
    """
    row = EventFeedback.objects.filter(event=event, user=user).first()
    return FeedbackStatus(
        can_give=_eligible(user, event, timezone.now()),
        closes_at=_closes_at(event),
        rating=row.rating if row is not None else None,
        comment=row.comment if row is not None else "",
    )


def _checked_rating(rating: int) -> int:
    """Check a rating is a whole number from 1 to 5. A bool is refused even though it is an int.

    Args:
        rating: The rating the student chose.

    Returns:
        The rating, unchanged.

    Raises:
        ValidationError: If the rating is out of range or not a whole number.
    """
    if isinstance(rating, bool) or not RATING_MIN <= rating <= RATING_MAX:
        raise ValidationError(f"Choose a rating from {RATING_MIN} to {RATING_MAX}.")
    return rating


def _checked_comment(comment: str) -> str:
    """Strip a comment and check its length.

    Args:
        comment: The comment the student typed.

    Returns:
        The stripped comment. It may be empty.

    Raises:
        ValidationError: If the stripped comment is longer than COMMENT_MAX characters.
    """
    text = comment.strip()
    if len(text) > COMMENT_MAX:
        raise ValidationError(f"Keep the comment to {COMMENT_MAX} characters or fewer.")
    return text


@transaction.atomic
def save_feedback(user: User, event: Event, *, rating: int, comment: str) -> EventFeedback:
    """Save or change a student's rating and comment on an event they checked in to.

    The User row is locked first, so an erasure cannot commit between the eligibility check and
    the write, and two saves by one student leave one row. The Event row is locked next, so the
    published status and the window are read as they are at the write. No audit event is written,
    as for interest marks.

    Args:
        user: The signed-in student.
        event: The event.
        rating: A whole number from 1 to 5.
        comment: The comment. It is stripped and may be empty.

    Returns:
        The EventFeedback row, new or updated.

    Raises:
        PermissionDenied: If the account is closed.
        ValidationError: If the student may not give feedback now, or the rating or comment is
            not acceptable.
    """
    lock_user_for_write(user, _CLOSED_REFUSAL)
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if _officer_user_ids(locked).filter(user_id=user.pk).exists():
        raise ValidationError(_OFFICER_REFUSAL)
    if not _eligible(user, locked, timezone.now()):
        raise ValidationError(_WINDOW_REFUSAL)
    feedback, _ = EventFeedback.objects.update_or_create(
        event=locked,
        user=user,
        defaults={
            "rating": _checked_rating(rating),
            "comment": _checked_comment(comment),
        },
    )
    return feedback


@transaction.atomic
def join_feedback(user: User, joined: User) -> None:
    """Give the ratings of a launch-only account to the account it is joined to.

    When both rated one event, the rating of the account that stays is kept, so that one person
    counts once. The caller holds both User rows.

    Args:
        user: The account that stays.
        joined: The account that goes.
    """
    theirs = EventFeedback.objects.filter(user=joined)
    theirs.filter(event__in=EventFeedback.objects.filter(user=user).values("event")).delete()
    theirs.update(user=user)


def delete_feedback(actor: User, rows: QuerySet[EventFeedback]) -> None:
    """Delete abusive or fraudulent answers for campus staff, with one audit event for each.

    The audit event names the event only. The student, the rating and the comment are gone with
    the row, and the log must not keep them.

    Args:
        actor: The staff member deleting the answers.
        rows: The answers to delete.
    """
    for row in rows.select_related("event__organization"):
        event = row.event
        row.delete()
        record("feedback.deleted", event, actor=actor, organization=event.organization)


def feedback_summary(actor: User, event: Event) -> FeedbackSummary:
    """Return the feedback summary, without names, for officers and staff of the event.

    Nothing is shown before the event has ended. An officer may move the end, and moving it into
    the future hides the results until the event has ended again.

    Below MIN_RESPONSES_SHOWN answers only their number is given. That is a minimum and not a
    guarantee: the results are live, so a manager who reads them before and after one person
    answers can work out what that person sent. The payload never carries ids, names or timestamps.

    Every answer counts. Who may answer is settled when each answer is sent and is not checked
    again here, so an answer stays when its check-in is voided, when its author becomes an officer
    or their club a co-host, and when the end of the event moves.

    Args:
        actor: The signed-in user asking. Must run the event.
        event: The event.

    Returns:
        The response count and the threshold. Below the threshold the other three keys are None.

    Raises:
        PermissionDenied: If the actor does not run the event.
        ValidationError: If the event has not ended yet.
    """
    if not can_manage_event(actor, event):
        raise PermissionDenied("You cannot see feedback for this event.")
    if timezone.now() < event.ends_at:
        raise ValidationError(_RESULTS_REFUSAL)
    rows = EventFeedback.objects.filter(event=event)
    count = rows.count()
    if count < MIN_RESPONSES_SHOWN:
        return {
            "response_count": count,
            "minimum_shown": MIN_RESPONSES_SHOWN,
            "average": None,
            "distribution": None,
            "comments": None,
        }
    average = rows.aggregate(value=Avg("rating"))["value"]
    tallies = dict(
        rows.order_by().values("rating").annotate(n=Count("pk")).values_list("rating", "n")
    )
    comments = sorted(
        rows.exclude(comment="").values_list("comment", flat=True),
        key=lambda text: (text.casefold(), text),
    )
    return {
        "response_count": count,
        "minimum_shown": MIN_RESPONSES_SHOWN,
        "average": round(float(average or 0), 1),
        "distribution": {
            str(value): tallies.get(value, 0) for value in range(RATING_MIN, RATING_MAX + 1)
        },
        "comments": comments,
    }
