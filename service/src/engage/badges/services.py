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
from datetime import date
from typing import Any, TypedDict

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.events.models import Attendance
from engage.media.models import MediaAsset
from engage.media.references import is_referenced
from engage.notifications.models import NotificationKind
from engage.notifications.services import notify
from engage.organizations.models import Membership, OfficerTermRecord, Organization, Term

from .models import BadgeAward, BadgeClass, BadgeEvaluationRun

logger = logging.getLogger("engage.badges")

BADGE_RECORD_PATH = "/me/record"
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


def _attendance_evidence(badge: BadgeClass) -> dict[uuid.UUID, list[str]]:
    """Return, per student, the counted check-in ids in the order they happened.

    A check-in counts when it is not voided, the event belongs to a club, and the event matches the
    badge's issuer club and category when it has them.

    Args:
        badge: The badge whose rule is counted.

    Returns:
        Attendance ids by student, earliest event first.
    """
    attendances = Attendance.objects.filter(
        checked_in_at__isnull=False,
        voided_at__isnull=True,
        registration__event__organization__kind=Organization.Kind.CLUB,
    )
    if badge.issuer_id is not None:
        attendances = attendances.filter(registration__event__organization_id=badge.issuer_id)
    if badge.rule_category:
        attendances = attendances.filter(registration__event__category=badge.rule_category)
    rows = attendances.order_by("registration__event__starts_at", "id").values_list(
        "registration__user_id", "id"
    )
    counted: dict[uuid.UUID, list[str]] = defaultdict(list)
    for user_id, attendance_id in rows:
        counted[user_id].append(str(attendance_id))
    return counted


def _officer_term_evidence(
    badge: BadgeClass, terms: Sequence[Term], *, today: date
) -> dict[uuid.UUID, list[str]]:
    """Return, per student, the distinct terms with an officer seat, earliest term first.

    A current seat counts under the term it is set to, once that term has started. A past seat is
    placed in the term that holds its start day, as the involvement record places it. A seat with
    no term, or with a term that has not started yet, does not count.

    Args:
        badge: The badge whose rule is counted.
        terms: Every term, ordered latest start first.
        today: The campus day. A seat counts only when its term started on or before this day.

    Returns:
        Term ids by student, earliest term first.
    """
    seats = Membership.objects.filter(
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        term__isnull=False,
        term__starts_on__lte=today,
        organization__kind=Organization.Kind.CLUB,
    )
    past = OfficerTermRecord.objects.filter(organization__kind=Organization.Kind.CLUB)
    if badge.issuer_id is not None:
        seats = seats.filter(organization_id=badge.issuer_id)
        past = past.filter(organization_id=badge.issuer_id)
    held: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for user_id, term_id in seats.values_list("user_id", "term_id"):
        held[user_id].add(term_id)
    for user_id, term_id, started_on in past.values_list("user_id", "term_id", "started_on"):
        if term_id is not None:
            held[user_id].add(term_id)
            continue
        term = _term_containing(terms, started_on)
        if term is not None:
            held[user_id].add(term.pk)
    ordered_terms = list(reversed(terms))
    return {user_id: _ordered_ids(ordered_terms, ids) for user_id, ids in held.items()}


def _member_term_evidence(
    badge: BadgeClass, terms: Sequence[Term], *, today: date
) -> dict[uuid.UUID, list[str]]:
    """Return, per student, the distinct terms overlapped by a club membership.

    This is an approximation, because Engage keeps no leave date. A membership runs from its
    approval day (or its creation day when it has no approval day) to today while it is active.
    A membership that has since left runs to the day of its last change. Only approved or active
    memberships count, and removed or declined ones never do. A term counts when the membership
    covers the term's midpoint, so a short overlap at either end does not count. A rejoin counts
    from the latest approval.

    Args:
        badge: The badge whose rule is counted.
        terms: Every term, ordered latest start first.
        today: The campus day the membership runs to while it is active.

    Returns:
        Term ids by student, earliest term first.
    """
    memberships = Membership.objects.filter(
        organization__kind=Organization.Kind.CLUB,
        state__in=[Membership.State.ACTIVE, Membership.State.LEFT],
    )
    if badge.issuer_id is not None:
        memberships = memberships.filter(organization_id=badge.issuer_id)
    held: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    rows = memberships.values_list("user_id", "state", "decision_at", "created_at", "updated_at")
    for user_id, state, decision_at, created_at, updated_at in rows:
        if state == Membership.State.LEFT and decision_at is None:
            continue
        start_day = timezone.localdate(decision_at or created_at)
        if state == Membership.State.ACTIVE:
            end_day = max(start_day, today)
        else:
            end_day = max(start_day, timezone.localdate(updated_at))
        for term in terms:
            if start_day <= _term_midpoint(term) <= end_day:
                held[user_id].add(term.pk)
    ordered_terms = list(reversed(terms))
    return {user_id: _ordered_ids(ordered_terms, ids) for user_id, ids in held.items()}


def qualifying_evidence(badge: BadgeClass, *, today: date) -> dict[uuid.UUID, dict[str, list[str]]]:
    """Return the students who meet a badge's rule, with the ids that earn it.

    Args:
        badge: The badge to evaluate. Its active flag is not checked here.
        today: The campus day, used by the membership rule.

    Returns:
        Evidence by student. Each entry holds the first ``rule_count`` counted ids under
        ``attendance_ids`` for the events rule, or ``term_ids`` for the term rules.

    Raises:
        ValueError: If the badge has an unknown rule type.
    """
    terms = list(Term.objects.order_by("-starts_on", "name", "id"))
    if badge.rule_type == BadgeClass.RuleType.ATTENDED_EVENTS:
        counted = _attendance_evidence(badge)
        key = "attendance_ids"
    elif badge.rule_type == BadgeClass.RuleType.OFFICER_TERM:
        counted = _officer_term_evidence(badge, terms, today=today)
        key = "term_ids"
    elif badge.rule_type == BadgeClass.RuleType.MEMBER_TERMS:
        counted = _member_term_evidence(badge, terms, today=today)
        key = "term_ids"
    else:
        raise ValueError(f"Unknown badge rule: {badge.rule_type}")
    return {
        user_id: {key: ids[: badge.rule_count]}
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


def evaluate_badges(*, today: date | None = None) -> int:
    """Give every badge to each student who meets an active badge's rule and does not have it yet.

    Running it twice gives nothing new the second time. A revoked award is never given again, and
    a student who has an award row of any kind is skipped. Erased and inactive accounts are skipped.

    Args:
        today: The campus day to evaluate as. Defaults to today in the campus time zone.

    Returns:
        The number of awards written in this call.
    """
    day = today or timezone.localdate()
    awarded = 0
    active_badges = BadgeClass.objects.filter(active=True).filter(
        Q(issuer__isnull=True) | Q(issuer__status=Organization.Status.ACTIVE)
    )
    for badge in active_badges.select_related("issuer").order_by("pk"):
        evidence_by_user = qualifying_evidence(badge, today=day)
        if not evidence_by_user:
            continue
        already = set(BadgeAward.objects.filter(badge=badge).values_list("user_id", flat=True))
        pending = set(evidence_by_user) - already
        if not pending:
            continue
        users = User.objects.filter(
            pk__in=pending, is_active=True, deleted_at__isnull=True
        ).order_by("pk")
        for user in users:
            if _award_once(badge, user, evidence_by_user[user.pk]):
                awarded += 1
    logger.info("Badge evaluation for %s wrote %d awards", day.isoformat(), awarded)
    return awarded


def run_daily_badge_evaluation(*, today: date | None = None) -> int:
    """Run the badge evaluator once for a campus day, and do nothing when that day already ran.

    The day's marker is written before evaluating. A run that fails is not retried until the next
    day, and the next run catches up, because every run checks every student.

    Args:
        today: The campus day. Defaults to today in the campus time zone.

    Returns:
        The number of awards written, or 0 when the day was already claimed.
    """
    day = today or timezone.localdate()
    _, claimed = BadgeEvaluationRun.objects.get_or_create(day=day)
    if not claimed:
        return 0
    return evaluate_badges(today=day)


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


def badge_record_items(user: User) -> list[BadgeRecordItem]:
    """Return a student's live awards in the shape the involvement record shows.

    Args:
        user: The student whose record is built.

    Returns:
        One item per live award, oldest first. A campus-wide badge is issued by the campus name.
    """
    items: list[BadgeRecordItem] = []
    for award in active_awards_for(user):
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
