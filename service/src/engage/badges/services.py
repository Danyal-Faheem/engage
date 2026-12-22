"""Badge rules, the nightly evaluator, awards and revocation.

The rules count only what Engage verified: checked-in attendance at club events, officer seats and
club memberships. Course spaces are LMS enrolments, so they never count. Every award is written
under the student's row lock, so an erased or deactivated account never receives one.

This module must not import ``engage.organizations.services``: that module imports the record
reader defined here.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from typing import Any, TypedDict

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, Count, Exists, F, OuterRef, Q, QuerySet, Subquery, When
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.events.models import Attendance, Event, RecordSource
from engage.media.models import MediaAsset
from engage.media.references import is_referenced
from engage.notifications.models import NotificationKind
from engage.notifications.services import notify
from engage.organizations.models import (
    STILL_IMPORTED,
    Membership,
    OfficerTermRecord,
    Organization,
    Term,
)

from .models import BadgeAward, BadgeClass, BadgeEvaluationRun

logger = logging.getLogger("engage.badges")

BADGE_RECORD_PATH = "/me/record"
# Most new awards one worker pass writes. A pass that reaches it resumes on the next loop.
BADGE_AWARDS_PER_RUN = 500
# When an import created a membership. None for one that is from Engage, or was renewed there.
_IMPORTED_AT = Case(When(STILL_IMPORTED, then=F("created_at")))
_AWARD_REFUSAL = "This account is closed. Erased or inactive users cannot receive a badge."
# Fields that staff changes are audited on. They hold ids and plain settings, never learner data.
_AUDITED_FIELDS: tuple[str, ...] = (
    "name",
    "description",
    "rule_type",
    "rule_count",
    "rule_category",
    "active",
    "issuer_id",
    "image_id",
)


class BadgeRecordItem(TypedDict):
    """One earned badge on an involvement record or a shared record."""

    id: uuid.UUID
    name: str
    description: str
    image_url: str | None
    issuer_name: str
    awarded_on: date


def _ordered_ids(terms: Sequence[Term], term_ids: Iterable[uuid.UUID]) -> list[str]:
    """Return term ids as strings, in the term order the list was given in.

    Args:
        terms: Terms ordered by start date, earliest first.
        term_ids: The term ids to keep.

    Returns:
        The matching ids, earliest term first.
    """
    wanted = set(term_ids)
    return [str(term.pk) for term in terms if term.pk in wanted]


def _term_containing(terms: Sequence[Term], day: date) -> Term | None:
    """Return the term whose inclusive dates contain a day.

    This is the placement the involvement record uses for a past officer seat that has no term,
    so the badge and the record agree. Terms are expected to be ordered latest start first, as
    ``current_term`` breaks ties in that order.

    Args:
        terms: Terms ordered latest start first.
        day: The day to place.

    Returns:
        The first containing term, or None.
    """
    for term in terms:
        if term.starts_on <= day <= term.ends_on:
            return term
    return None


def _term_midpoint(term: Term) -> date:
    """Return the day halfway through a term, rounded down.

    Args:
        term: The term.

    Returns:
        The midpoint day, which is inside the term's inclusive dates.
    """
    return term.starts_on + (term.ends_on - term.starts_on) // 2


def _counted_attendance(badge: BadgeClass) -> QuerySet[Attendance]:
    """Return the check-ins that count toward a badge's checked-in events rule.

    A check-in counts when it is not voided, the event belongs to a club, and the event matches the
    badge's issuer club and category when it has them. An imported check-in counts only when
    ``ENGAGE_IMPORT_COUNTS_FOR_BADGES`` is on.

    Args:
        badge: The badge whose rule is counted.

    Returns:
        The counted check-ins.
    """
    attendances = Attendance.objects.filter(
        checked_in_at__isnull=False,
        voided_at__isnull=True,
        registration__event__organization__kind=Organization.Kind.CLUB,
    )
    if not settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES:
        attendances = attendances.filter(source=RecordSource.ENGAGE)
    if badge.issuer_id is not None:
        attendances = attendances.filter(registration__event__organization_id=badge.issuer_id)
    if badge.rule_category:
        attendances = attendances.filter(registration__event__category=badge.rule_category)
    return attendances


def _attended_user_ids(badge: BadgeClass) -> QuerySet[Any]:
    """Return the students whose counted check-ins reach the badge's count, as a subquery.

    The count is one aggregate in SQL, so no check-in rows are loaded to find the students.

    Args:
        badge: The badge whose events rule is counted.

    Returns:
        A queryset of student ids, one row for each student who qualifies.
    """
    return (
        _counted_attendance(badge)
        .order_by()
        .values("registration__user_id")
        .annotate(total=Count("id"))
        .filter(total__gte=badge.rule_count)
        .values("registration__user_id")
    )


def _attendance_evidence_for(
    badge: BadgeClass, user_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, list[str]]]:
    """Return the counted check-in ids for some students, earliest event first.

    Only the first ``rule_count`` ids are kept, so the evidence holds the ids that earned the badge.
    A student with fewer counted check-ins than that gets no evidence, because a void between the
    count and this read must not earn the badge. Students who are not in ``user_ids`` are not read.

    Args:
        badge: The badge whose events rule is counted.
        user_ids: The students whose check-ins are read.

    Returns:
        Evidence by student, under ``attendance_ids``.
    """
    rows = (
        _counted_attendance(badge)
        .filter(registration__user_id__in=list(user_ids))
        .order_by("registration__event__starts_at", "id")
        .values_list("registration__user_id", "id")
    )
    counted: dict[uuid.UUID, list[str]] = defaultdict(list)
    for user_id, attendance_id in rows:
        if len(counted[user_id]) < badge.rule_count:
            counted[user_id].append(str(attendance_id))
    return {
        user_id: {"attendance_ids": ids}
        for user_id, ids in counted.items()
        if len(ids) >= badge.rule_count
    }


def _term_counts_after_import(
    term: Term, imported_at: datetime | None, *, has_left: bool = False
) -> bool:
    """Check whether a term counts for a membership that may have come from an import.

    Imported history earns nothing by itself, so an imported membership counts from the first term
    that starts after the import. ``ENGAGE_IMPORT_COUNTS_FOR_BADGES`` lets earlier terms count too.

    Args:
        term: The term the membership or seat would count for.
        imported_at: When an import created the membership, or None when Engage did or the person
            joined again in Engage.
        has_left: Whether the member has left. Engage does not know when a member left another
            system, so the setting never counts earlier terms for them.

    Returns:
        True when the term may count.
    """
    if imported_at is None or (settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES and not has_left):
        return True
    return term.starts_on > timezone.localdate(imported_at)


def _officer_term_evidence(
    badge: BadgeClass, terms: Sequence[Term], *, today: date, only: Q | None = None
) -> dict[uuid.UUID, list[str]]:
    """Return, per student, the distinct terms with an officer seat, earliest term first.

    A current seat counts under the term it is set to, once that term has started. A past seat is
    placed in its own term, or without one in the term that holds its start day, as the involvement
    record places it. A current seat with no term or a term that has not started yet does not
    count, nor one in a club the student joined after ``today``. A past seat does not count when it
    or its term started after ``today``, or when it ended before its term started. A seat on an
    imported membership follows ``_term_counts_after_import``.

    Args:
        badge: The badge whose rule is counted.
        terms: Every term, ordered latest start first.
        today: The campus day. A seat counts only when it and its term started by this day.
        only: Which seats to read, by user and organization. All of them when omitted.

    Returns:
        Term ids by student, earliest term first.
    """
    seats = Membership.objects.filter(
        only or Q(),
        Q(decision_at__isnull=True) | Q(decision_at__date__lte=today),
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        term__isnull=False,
        term__starts_on__lte=today,
        organization__kind=Organization.Kind.CLUB,
    )
    # A past seat does not link to its membership, so the import date is read from the same club.
    # The date of someone who joined again in Engage still holds for the seats from before that.
    imported = Membership.objects.filter(
        STILL_IMPORTED
        | Q(decision_at__isnull=True)
        | Q(decision_at__date__gt=OuterRef("started_on")),
        organization_id=OuterRef("organization_id"),
        user_id=OuterRef("user_id"),
        origin=Membership.Origin.IMPORTED,
    )
    past = OfficerTermRecord.objects.filter(
        only or Q(),
        Q(term__isnull=True) | Q(term__starts_on__lte=F("ended_on")),
        Q(term__isnull=True) | Q(term__starts_on__lte=today),
        organization__kind=Organization.Kind.CLUB,
        started_on__lte=today,
    ).annotate(imported_at=Subquery(imported.values("created_at")[:1]))
    if badge.issuer_id is not None:
        seats = seats.filter(organization_id=badge.issuer_id)
        past = past.filter(organization_id=badge.issuer_id)
    held: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    terms_by_id = {term.pk: term for term in terms}
    for user_id, term_id, imported_at in seats.annotate(imported_at=_IMPORTED_AT).values_list(
        "user_id", "term_id", "imported_at"
    ):
        term = terms_by_id.get(term_id)
        if term is not None and _term_counts_after_import(term, imported_at):
            held[user_id].add(term.pk)
    for user_id, term_id, started_on, imported_at in past.values_list(
        "user_id", "term_id", "started_on", "imported_at"
    ):
        term = terms_by_id.get(term_id) if term_id else _term_containing(terms, started_on)
        if term is not None and _term_counts_after_import(term, imported_at):
            held[user_id].add(term.pk)
    ordered_terms = list(reversed(terms))
    return {user_id: _ordered_ids(ordered_terms, ids) for user_id, ids in held.items()}


def _member_term_evidence(
    badge: BadgeClass, terms: Sequence[Term], *, today: date, only: Q | None = None
) -> dict[uuid.UUID, list[str]]:
    """Return, per student, the distinct terms overlapped by a club membership.

    This is an approximation, because Engage keeps no leave date. A membership runs from its
    approval day (or its creation day when it has no approval day) to today while it is active.
    A membership that has since left runs to the day of its last change, or to today when that is
    earlier. Only approved or active memberships count, and removed or declined ones never do. A
    term counts when the membership covers the term's midpoint, so a short overlap at either end
    does not count. A rejoin counts from the latest approval. An imported membership follows
    ``_term_counts_after_import``.

    Args:
        badge: The badge whose rule is counted.
        terms: Every term, ordered latest start first.
        today: The campus day the membership runs to while it is active.
        only: Which memberships to read, by user and organization. All of them when omitted.

    Returns:
        Term ids by student, earliest term first.
    """
    memberships = Membership.objects.filter(
        only or Q(),
        organization__kind=Organization.Kind.CLUB,
        state__in=[Membership.State.ACTIVE, Membership.State.LEFT],
    )
    if badge.issuer_id is not None:
        memberships = memberships.filter(organization_id=badge.issuer_id)
    held: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    rows = memberships.annotate(imported_at=_IMPORTED_AT).values_list(
        "user_id", "state", "decision_at", "created_at", "updated_at", "imported_at"
    )
    for user_id, state, decision_at, created_at, updated_at, imported_at in rows:
        if state == Membership.State.LEFT and decision_at is None:
            continue
        has_left = state == Membership.State.LEFT
        start_day = timezone.localdate(decision_at or created_at)
        end_day = today
        if state == Membership.State.LEFT:
            end_day = min(today, timezone.localdate(updated_at))
        for term in terms:
            covered = start_day <= _term_midpoint(term) <= end_day
            if covered and _term_counts_after_import(term, imported_at, has_left=has_left):
                held[user_id].add(term.pk)
    ordered_terms = list(reversed(terms))
    return {user_id: _ordered_ids(ordered_terms, ids) for user_id, ids in held.items()}


def _term_evidence(
    badge: BadgeClass, *, today: date, only: Q | None = None
) -> dict[uuid.UUID, dict[str, list[str]]]:
    """Return the term evidence for students who meet an officer or membership rule.

    Args:
        badge: The badge whose term rule is counted.
        today: The campus day to count as.
        only: Which seats or memberships to read, by user and organization. All when omitted.

    Returns:
        Evidence by student, under ``term_ids``. Only the first ``rule_count`` terms are kept.

    Raises:
        ValueError: If the badge has a rule that is not a term rule.
    """
    terms = list(Term.objects.order_by("-starts_on", "name", "id"))
    if badge.rule_type == BadgeClass.RuleType.OFFICER_TERM:
        counted = _officer_term_evidence(badge, terms, today=today, only=only)
    elif badge.rule_type == BadgeClass.RuleType.MEMBER_TERMS:
        counted = _member_term_evidence(badge, terms, today=today, only=only)
    else:
        raise ValueError(f"Unknown badge rule: {badge.rule_type}")
    return {
        user_id: {"term_ids": ids[: badge.rule_count]}
        for user_id, ids in counted.items()
        if len(ids) >= badge.rule_count
    }


def _award_once(badge: BadgeClass, user: User, evidence: dict[str, list[str]]) -> bool:
    """Give one badge to one student, notify them and audit it, all in one transaction.

    The user row is locked first, so an erasure that is in progress is seen before the award. An
    existing award, revoked or not, is never written again.

    Args:
        badge: The badge being given.
        user: The student who meets the rule.
        evidence: The counted ids to store with the award.

    Returns:
        True when a new award was written, False when the student was skipped or already had it.
    """
    with transaction.atomic():
        try:
            lock_user_for_write(user, _AWARD_REFUSAL)
        except PermissionDenied:
            return False
        award, created = BadgeAward.objects.get_or_create(
            badge=badge, user=user, defaults={"evidence": evidence}
        )
        if not created:
            return False
        record(
            "badge_award.granted",
            award,
            organization=badge.issuer,
            changes={"badge": badge.name, "rule_type": badge.rule_type},
        )
        text = f"You earned the {badge.name} badge. It is now on your involvement record."
        notify(
            user,
            NotificationKind.BADGE_AWARDED,
            title=f"You earned {badge.name}",
            body=text,
            url=BADGE_RECORD_PATH,
            organization=badge.issuer,
            email_subject=f"You earned the {badge.name} badge",
            email_body=text,
        )
    return True


def _awards_new_students(badge: BadgeClass) -> bool:
    """Check whether a badge may give new awards: it is active, and its club, if any, is active.

    Args:
        badge: The badge, with its issuer loaded.

    Returns:
        True when the badge may give new awards.
    """
    issuer_is_active = badge.issuer is None or badge.issuer.status == Organization.Status.ACTIVE
    return badge.active and issuer_is_active


def _remove_unqualified_awards(badge: BadgeClass) -> None:
    """Delete the live awards whose counted check-ins no longer reach the badge's count.

    A removed award is deleted, not revoked, so a student who later checks in honestly can earn the
    badge again. Revoked awards are kept, so a staff revocation is never undone. Each removal is
    audited in the same transaction.

    Args:
        badge: An attended-events badge.
    """
    stale = BadgeAward.objects.filter(badge=badge, revoked_at__isnull=True).exclude(
        user_id__in=_attended_user_ids(badge)
    )
    for award in list(stale):
        with transaction.atomic():
            record(
                "badge_award.removed",
                award,
                organization=badge.issuer,
                changes={"badge": badge.name, "reason": "check_in_voided"},
            )
            award.delete()


def _pending_users(badge: BadgeClass, qualifying: Any) -> QuerySet[User]:
    """Return the open accounts that meet a rule and hold no award row for the badge.

    Students who hold the badge, revoked or not, are excluded in SQL, so they are never loaded.

    Args:
        badge: The badge being given.
        qualifying: The ids of the students who meet the rule, as a list or a subquery.

    Returns:
        The students, lowest primary key first.
    """
    holders = BadgeAward.objects.filter(badge=badge, user_id=OuterRef("pk"))
    return (
        User.objects.filter(pk__in=qualifying, is_active=True, deleted_at__isnull=True)
        .filter(~Exists(holders))
        .order_by("pk")
    )


def _evaluate_badge(badge: BadgeClass, *, today: date, budget: int | None) -> tuple[int, bool]:
    """Give one badge to the students who now meet its rule, writing at most ``budget`` awards.

    Args:
        badge: The badge to evaluate.
        today: The campus day, used by the membership rule.
        budget: The most awards this call may write, or None for no limit.

    Returns:
        The number of awards written, and whether every student who qualifies was reached.
    """
    attended = badge.rule_type == BadgeClass.RuleType.ATTENDED_EVENTS
    if attended:
        _remove_unqualified_awards(badge)
    if not _awards_new_students(badge):
        return 0, True
    term_evidence: dict[uuid.UUID, dict[str, list[str]]] = (
        {} if attended else _term_evidence(badge, today=today)
    )
    qualifying: Any = _attended_user_ids(badge) if attended else list(term_evidence)
    pending = _pending_users(badge, qualifying)
    if budget is None:
        page, more = list(pending), False
    else:
        page = list(pending[: budget + 1])
        more = len(page) > budget
        page = page[:budget]
    if not page:
        return 0, True
    evidence = (
        _attendance_evidence_for(badge, [user.pk for user in page]) if attended else term_evidence
    )
    awarded = 0
    for user in page:
        if user.pk in evidence and _award_once(badge, user, evidence[user.pk]):
            awarded += 1
    return awarded, not more


def _evaluate_pass(day: date, *, limit: int | None) -> tuple[int, bool]:
    """Evaluate every badge in turn, stopping once the award limit is reached.

    Args:
        day: The campus day to evaluate as.
        limit: The most new awards this pass may write, or None for no limit.

    Returns:
        The number of awards written, and whether every badge was finished within the limit.
    """
    awarded = 0
    for badge in BadgeClass.objects.select_related("issuer").order_by("pk"):
        budget = None if limit is None else limit - awarded
        if budget == 0:
            return awarded, False
        try:
            count, finished = _evaluate_badge(badge, today=day, budget=budget)
        except Exception:
            # A failing badge counts as finished for the day, so it is not retried on every loop.
            logger.exception("Badge %s could not be evaluated for %s", badge.pk, day)
            continue
        awarded += count
        if not finished:
            return awarded, False
    return awarded, True


def evaluate_badges(*, today: date | None = None) -> int:
    """Give every badge to each student who meets an active badge's rule and does not have it yet.

    Running it twice gives nothing new the second time. A student who has an award row of any kind,
    revoked or not, is skipped. Erased and inactive accounts are skipped. This call has no limit;
    the nightly worker uses ``run_daily_badge_evaluation``, which is capped.

    Args:
        today: The campus day to evaluate as. Defaults to today in the campus time zone.

    Returns:
        The number of awards written in this call.
    """
    day = today or timezone.localdate()
    awarded, _ = _evaluate_pass(day, limit=None)
    logger.info("Badge evaluation for %s wrote %d awards", day.isoformat(), awarded)
    return awarded


def run_daily_badge_evaluation(*, today: date | None = None) -> int:
    """Run one capped pass of the badge evaluator for a campus day, and do nothing once it is done.

    A pass writes at most ``BADGE_AWARDS_PER_RUN`` awards. The day is marked finished only when
    every badge was reached, so a pass that hit the cap resumes on the next worker loop. Students
    who already hold a badge are excluded in SQL, so each resumed pass starts where the last one
    stopped. A badge that raises is logged and counts as reached, so one bad badge cannot hold the
    day open and is retried on the next campus day. An error outside any badge leaves the day open.

    Args:
        today: The campus day. Defaults to today in the campus time zone.

    Returns:
        The number of awards written by this pass, or 0 when the day is already finished.
    """
    day = today or timezone.localdate()
    run, _ = BadgeEvaluationRun.objects.get_or_create(day=day)
    if run.finished_at is not None:
        return 0
    awarded, finished = _evaluate_pass(day, limit=BADGE_AWARDS_PER_RUN)
    if finished:
        BadgeEvaluationRun.objects.filter(day=day).update(finished_at=timezone.now())
    logger.info("Badge evaluation for %s wrote %d awards (finished: %s)", day, awarded, finished)
    return awarded


def revoke_badge_award(actor: User, award: BadgeAward) -> bool:
    """Revoke an award so it no longer shows. Revoking twice does nothing the second time.

    The revocation is one conditional update, so it needs no row lock. The award row stays, which
    keeps the revoked student from being given the badge again.

    Args:
        actor: The staff member who revokes the award.
        award: The award to revoke.

    Returns:
        True when this call revoked the award, False when it was already revoked.
    """
    now = timezone.now()
    with transaction.atomic():
        updated = BadgeAward.objects.filter(pk=award.pk, revoked_at__isnull=True).update(
            revoked_at=now
        )
        if not updated:
            return False
        record(
            "badge_award.revoked",
            award,
            actor=actor,
            organization=award.badge.issuer,
            changes={"badge": award.badge.name},
        )
    award.revoked_at = now
    return True


def save_badge_class(actor: User, badge: BadgeClass, *, created: bool) -> None:
    """Save a badge class from the staff admin, audit the change and release a replaced image.

    Args:
        actor: The staff member saving the badge.
        badge: The badge to save. Its fields are already validated by the form.
        created: True when the badge is new.

    Raises:
        ValidationError: If the model rules refuse the badge.
    """
    with transaction.atomic():
        previous: BadgeClass | None = None
        if created:
            badge.created_by = actor
        else:
            previous = BadgeClass.objects.get(pk=badge.pk)
        badge.full_clean()
        badge.save()
        changes: dict[str, Any]
        if previous is None:
            changes = {field: getattr(badge, field) for field in _AUDITED_FIELDS}
        else:
            changes = {
                field: [getattr(previous, field), getattr(badge, field)]
                for field in _AUDITED_FIELDS
                if getattr(previous, field) != getattr(badge, field)
            }
            if previous.image_id != badge.image_id:
                if badge.image_id is not None:
                    MediaAsset.objects.filter(pk=badge.image_id).update(orphaned_at=None)
                # A logo that a club still uses, or another badge uses, stays in use.
                if previous.image_id is not None and not is_referenced(previous.image_id):
                    MediaAsset.objects.filter(pk=previous.image_id).update(
                        orphaned_at=timezone.now()
                    )
        record(
            "badge_class.created" if created else "badge_class.updated",
            badge,
            actor=actor,
            organization=badge.issuer,
            changes=changes,
        )


def active_awards_for(user: User) -> QuerySet[BadgeAward]:
    """Return a student's awards that have not been revoked, oldest first.

    Args:
        user: The student.

    Returns:
        The awards, with the badge, its issuer and its image loaded.
    """
    return (
        BadgeAward.objects.filter(user=user, revoked_at__isnull=True)
        .select_related("badge__issuer", "badge__image")
        .order_by("awarded_at", "id")
    )


def _shown_items_earn(award: BadgeAward) -> bool:
    """Check whether a record without unlisted clubs still shows enough to earn a badge.

    The badge's own rule runs again as of the award day, on only the items that
    ``build_involvement_record`` keeps when it leaves unlisted clubs out. A badge that needed a
    hidden item, or that is older than the items shown, would tell the reader what is missing. A
    badge from an unlisted club never passes, because its rule counts that club alone.

    Args:
        award: The award, with its badge loaded.

    Returns:
        True when the items shown meet the badge's rule by themselves.
    """
    badge = award.badge
    listed = Organization.Visibility.LISTED
    if badge.rule_type == BadgeClass.RuleType.ATTENDED_EVENTS:
        shown = _counted_attendance(badge).filter(
            registration__user=award.user_id,
            registration__event__organization__visibility=listed,
            registration__event__audience=Event.Audience.CAMPUS,
            registration__event__status=Event.Status.PUBLISHED,
            checked_in_at__lte=award.awarded_at,
        )
        return shown.count() >= badge.rule_count
    # The daily check runs just after midnight. On a site that ran on UTC before it set a campus
    # zone, that can be the day before on campus, so the later of the two days counts.
    award_day = max(
        timezone.localdate(award.awarded_at), timezone.localdate(award.awarded_at, timezone=UTC)
    )
    return award.user_id in _term_evidence(
        badge,
        today=award_day,
        only=Q(user=award.user_id, organization__visibility=listed),
    )


def badge_record_items(user: User, *, include_unlisted: bool = True) -> list[BadgeRecordItem]:
    """Return a student's live awards in the shape the involvement record shows.

    Args:
        user: The student whose record is built.
        include_unlisted: Whether to keep badges that need an unlisted club or a members-only
            event to be earned.

    Returns:
        One item per live award, oldest first. A campus-wide badge is issued by the campus name.
    """
    items: list[BadgeRecordItem] = []
    for award in active_awards_for(user):
        if not include_unlisted and not _shown_items_earn(award):
            continue
        badge = award.badge
        image: MediaAsset | None = badge.image
        issuer_name = badge.issuer.name if badge.issuer is not None else settings.ENGAGE_BRAND_NAME
        items.append(
            BadgeRecordItem(
                id=award.pk,
                name=badge.name,
                description=badge.description,
                image_url=image.url if image is not None else None,
                issuer_name=str(issuer_name),
                awarded_on=timezone.localdate(award.awarded_at),
            )
        )
    return items
