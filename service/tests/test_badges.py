"""Badges: each rule at its boundaries, the nightly evaluator, awards and revocation."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from functools import partial
from io import StringIO
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

import engage.jobs.worker as worker_module
from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.badges import services as badge_services
from engage.badges.models import BadgeAward, BadgeClass, BadgeEvaluationRun
from engage.badges.services import (
    evaluate_badges,
    revoke_badge_award,
    run_daily_badge_evaluation,
    save_badge_class,
)
from engage.events.models import Attendance, Event, RecordSource
from engage.events.services import (
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    void_attendance,
)
from engage.media.models import MediaAsset
from engage.media.services import purge_unreferenced_media
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.organizations.models import Membership, OfficerTermRecord, Organization, Term
from engage.organizations.services import create_organization

TODAY = date(2027, 3, 1)  # Inside Spring 2027, so an active member runs through both terms.
# Spring 2027 is halfway on 13 March, so an active member counts it from then on.
PAST_SPRING_MIDPOINT = date(2027, 3, 20)


@pytest.fixture
def staff(db: Any) -> User:
    """Return a staff user who creates clubs and events."""
    return User.objects.create_user(email="badge-staff@example.edu", is_staff=True)


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student who earns badges."""
    return User.objects.create_user(email="badge-learner@example.edu", display_name="Ada")


@pytest.fixture
def fall(db: Any) -> Term:
    """Return Fall 2026, from 24 August to 18 December inclusive."""
    return Term.objects.create(
        name="Fall 2026", starts_on=date(2026, 8, 24), ends_on=date(2026, 12, 18)
    )


@pytest.fixture
def spring(db: Any) -> Term:
    """Return Spring 2027, from 11 January to 14 May inclusive."""
    return Term.objects.create(
        name="Spring 2027", starts_on=date(2027, 1, 11), ends_on=date(2027, 5, 14)
    )


@pytest.fixture
def robotics(staff: User) -> Organization:
    """Return an open club."""
    return create_organization(staff, slug="robotics", name="Robotics")


@pytest.fixture
def chess(staff: User) -> Organization:
    """Return a second open club."""
    return create_organization(staff, slug="chess", name="Chess")


def _badge(
    *,
    rule_type: str,
    rule_count: int = 2,
    issuer: Organization | None = None,
    category: str = "",
    active: bool = True,
    name: str = "Regular",
) -> BadgeClass:
    """Create a badge class directly, so a test controls every field.

    Args:
        rule_type: The rule the badge uses.
        rule_count: How many of the rule's items earn it.
        issuer: Club that issues it, or None for campus-wide.
        category: Event category for the events rule.
        active: Whether the badge awards new students.
        name: Badge name.

    Returns:
        The saved badge.
    """
    return BadgeClass.objects.create(
        name=name,
        rule_type=rule_type,
        rule_count=rule_count,
        issuer=issuer,
        rule_category=category,
        active=active,
    )


def _attend(
    staff: User,
    club: Organization,
    learner: User,
    *,
    title: str,
    starts: datetime,
    category: str = Event.Category.WORKSHOP,
) -> Attendance:
    """Create, publish and register for an event, check the learner in, then date the event.

    Args:
        staff: Actor creating and checking in.
        club: Hosting organization.
        learner: The student who attends.
        title: Event title.
        starts: The day the event is held.
        category: Event category.

    Returns:
        The attendance row.
    """
    soon = timezone.now() + timedelta(days=3)
    event = create_event(
        staff,
        club,
        title=title,
        starts_at=soon,
        ends_at=soon + timedelta(hours=1),
        category=category,
    )
    publish_event(staff, event)
    registration = register_for_event(event, learner)
    attendance = check_in_registration(staff, registration, checked_in_at=starts)
    Event.objects.filter(pk=event.pk).update(starts_at=starts, ends_at=starts + timedelta(hours=1))
    return attendance


def _seat(
    club: Organization, learner: User, term: Term | None, *, title: str = "President"
) -> Membership:
    """Give the learner an active officer seat in a club.

    Args:
        club: The club.
        learner: The officer.
        term: The term the seat is set to, or None.
        title: Seat title.

    Returns:
        The membership.
    """
    return Membership.objects.create(
        organization=club,
        user=learner,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title=title,
        term=term,
        decision_at=datetime(2026, 9, 1, 12, tzinfo=UTC),
    )


def _member(
    club: Organization,
    learner: User,
    *,
    joined: datetime,
    state: str = Membership.State.ACTIVE,
    changed: datetime | None = None,
) -> Membership:
    """Give the learner a club membership with fixed dates.

    Args:
        club: The club or course space.
        learner: The member.
        joined: The approval instant.
        state: Membership state.
        changed: When the row last changed. Used as the leave day for a left membership.

    Returns:
        The membership.
    """
    membership = Membership.objects.create(
        organization=club,
        user=learner,
        role=Membership.Role.MEMBER,
        state=state,
        decision_at=joined,
    )
    if changed is not None:
        Membership.objects.filter(pk=membership.pk).update(updated_at=changed)
    return membership


def _awards(badge: BadgeClass, learner: User) -> list[BadgeAward]:
    """Return the award rows for one student and badge.

    Args:
        badge: The badge.
        learner: The student.

    Returns:
        The rows, which may be empty.
    """
    return list(BadgeAward.objects.filter(badge=badge, user=learner))


# ---------------------------------------------------------------------------
# Rule: checked-in events
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_events_rule_awards_at_the_count_and_not_one_below(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Two check-ins earn a badge that needs two. One check-in does not."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    _attend(staff, robotics, learner, title="One", starts=datetime(2026, 10, 1, 18, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []

    _attend(staff, robotics, learner, title="Two", starts=datetime(2026, 10, 8, 18, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 1
    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert len(award.evidence["attendance_ids"]) == 2


@pytest.mark.django_db
def test_events_rule_evidence_is_the_earliest_counted_check_ins(
    staff: User, learner: User, robotics: Organization
) -> None:
    """The evidence holds exactly rule_count attendance ids, earliest event first."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    _attend(staff, robotics, learner, title="Late", starts=datetime(2026, 11, 1, tzinfo=UTC))
    early = _attend(
        staff, robotics, learner, title="Early", starts=datetime(2026, 9, 1, tzinfo=UTC)
    )
    middle = _attend(
        staff, robotics, learner, title="Middle", starts=datetime(2026, 10, 1, tzinfo=UTC)
    )

    evaluate_badges(today=TODAY)

    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert award.evidence == {"attendance_ids": [str(early.pk), str(middle.pk)]}


@pytest.mark.django_db
def test_voided_check_in_does_not_count(staff: User, learner: User, robotics: Organization) -> None:
    """A voided check-in is left out, so the count stays one short of the badge."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    _attend(staff, robotics, learner, title="Kept", starts=datetime(2026, 10, 1, tzinfo=UTC))
    voided = _attend(
        staff, robotics, learner, title="Voided", starts=datetime(2026, 10, 8, tzinfo=UTC)
    )
    void_attendance(staff, voided)

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_events_rule_category_filters_check_ins(
    staff: User, learner: User, robotics: Organization
) -> None:
    """With a category set, only check-ins at events of that category count."""
    badge = _badge(
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS,
        rule_count=2,
        category=Event.Category.SPEAKER,
    )
    _attend(
        staff,
        robotics,
        learner,
        title="Talk",
        starts=datetime(2026, 10, 1, tzinfo=UTC),
        category=Event.Category.SPEAKER,
    )
    _attend(staff, robotics, learner, title="Build", starts=datetime(2026, 10, 8, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0

    _attend(
        staff,
        robotics,
        learner,
        title="Second talk",
        starts=datetime(2026, 10, 15, tzinfo=UTC),
        category=Event.Category.SPEAKER,
    )

    assert evaluate_badges(today=TODAY) == 1
    assert len(_awards(badge, learner)) == 1


@pytest.mark.django_db
def test_club_badge_counts_only_its_own_club(
    staff: User, learner: User, robotics: Organization, chess: Organization
) -> None:
    """A badge issued by one club ignores check-ins at other clubs."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2, issuer=robotics)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    _attend(staff, chess, learner, title="Opening", starts=datetime(2026, 10, 8, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0

    _attend(staff, robotics, learner, title="Robots 2", starts=datetime(2026, 10, 15, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 1
    assert len(_awards(badge, learner)) == 1


@pytest.mark.django_db
def test_campus_badge_counts_every_club_but_never_a_course_space(
    staff: User, learner: User, robotics: Organization, chess: Organization
) -> None:
    """A campus badge counts club check-ins at any club, and course space check-ins never count."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    course = Organization.objects.create(
        slug="bio-101", name="Biology 101", kind=Organization.Kind.COURSE_SPACE, created_by=staff
    )
    _member(course, learner, joined=datetime(2026, 9, 10, 12, tzinfo=UTC))
    _attend(staff, course, learner, title="Lab", starts=datetime(2026, 10, 1, tzinfo=UTC))
    _attend(staff, course, learner, title="Lab 2", starts=datetime(2026, 10, 8, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0

    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 15, tzinfo=UTC))
    assert evaluate_badges(today=TODAY) == 0
    _attend(staff, chess, learner, title="Chess", starts=datetime(2026, 10, 22, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 1
    assert len(_awards(badge, learner)) == 1


# ---------------------------------------------------------------------------
# Rule: officer seats in distinct terms
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_officer_rule_counts_distinct_terms_including_past_seats(
    staff: User, learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A current seat and a past seat in two terms earn a badge that needs two terms."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=2)
    _seat(robotics, learner, fall)

    assert evaluate_badges(today=TODAY) == 0

    OfficerTermRecord.objects.create(
        user=learner,
        organization=robotics,
        title="Secretary",
        started_on=date(2027, 1, 20),
        ended_on=date(2027, 2, 10),
    )

    assert evaluate_badges(today=TODAY) == 1
    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert award.evidence == {"term_ids": [str(fall.pk), str(spring.pk)]}


@pytest.mark.django_db
def test_officer_rule_places_a_past_seat_by_its_term(
    learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A past seat counts toward its own term, even when its start day falls in another term."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)
    OfficerTermRecord.objects.create(
        user=learner,
        organization=robotics,
        term=fall,
        title="Secretary",
        started_on=date(2027, 1, 20),
        ended_on=date(2027, 2, 10),
    )

    assert evaluate_badges(today=TODAY) == 1
    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert award.evidence == {"term_ids": [str(fall.pk)]}


@pytest.mark.django_db
def test_officer_rule_two_seats_in_one_term_count_once(
    staff: User, learner: User, robotics: Organization, chess: Organization, fall: Term
) -> None:
    """Two officer seats in the same term are one term, so they do not reach a count of two."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=2)
    _seat(robotics, learner, fall)
    Membership.objects.create(
        organization=chess,
        user=learner,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="Treasurer",
        term=fall,
        decision_at=datetime(2026, 9, 1, 12, tzinfo=UTC),
    )

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_officer_seat_without_a_term_does_not_count(
    learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A seat that has no term cannot be placed in a term, so it does not count."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)
    _seat(robotics, learner, None)

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_officer_seat_in_a_term_that_has_not_started_counts_from_its_first_day(
    learner: User, robotics: Organization
) -> None:
    """A seat set to a future term does not count until that term starts."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)
    summer = Term.objects.create(
        name="Summer 2027", starts_on=date(2027, 6, 1), ends_on=date(2027, 8, 15)
    )
    _seat(robotics, learner, summer)

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []

    assert evaluate_badges(today=summer.starts_on) == 1
    assert BadgeAward.objects.get(badge=badge, user=learner).evidence == {
        "term_ids": [str(summer.pk)]
    }


@pytest.mark.django_db
def test_officer_rule_ignores_a_seat_that_ended_before_its_term_began(
    learner: User, robotics: Organization, spring: Term
) -> None:
    """A seat set to a coming term and ended before that term starts never counts for it."""
    _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)
    seat = OfficerTermRecord.objects.create(
        user=learner,
        organization=robotics,
        term=spring,
        title="Secretary",
        started_on=date(2027, 1, 8),
        ended_on=date(2027, 1, 10),
    )

    assert evaluate_badges(today=date(2027, 1, 10)) == 0
    assert evaluate_badges(today=TODAY) == 0

    OfficerTermRecord.objects.filter(pk=seat.pk).update(ended_on=spring.starts_on)
    assert evaluate_badges(today=TODAY) == 1


@pytest.mark.django_db
def test_officer_rule_issuer_scope_ignores_other_clubs(
    learner: User, robotics: Organization, chess: Organization, fall: Term, spring: Term
) -> None:
    """A club's officer badge ignores seats held at other clubs."""
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=2, issuer=robotics)
    _seat(chess, learner, fall)
    OfficerTermRecord.objects.create(
        user=learner,
        organization=chess,
        title="Secretary",
        started_on=date(2027, 1, 20),
        ended_on=date(2027, 2, 10),
    )

    assert evaluate_badges(today=TODAY) == 0

    _seat(robotics, learner, spring, title="Captain")

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


# ---------------------------------------------------------------------------
# Imported history
# ---------------------------------------------------------------------------


def _mark_imported(membership: Membership, *, on: datetime) -> None:
    """Make a membership look like an import created it on a day."""
    Membership.objects.filter(pk=membership.pk).update(
        origin=Membership.Origin.IMPORTED, created_at=on, updated_at=on
    )


@pytest.mark.django_db
def test_imported_check_ins_count_only_when_the_setting_is_on(
    staff: User, learner: User, robotics: Organization, settings: Any
) -> None:
    _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    attendance = _attend(
        staff, robotics, learner, title="Old", starts=datetime(2026, 9, 5, 18, tzinfo=UTC)
    )
    Attendance.objects.filter(pk=attendance.pk).update(source=RecordSource.IMPORTED)

    assert evaluate_badges(today=TODAY) == 0
    settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES = True
    assert evaluate_badges(today=TODAY) == 1


@pytest.mark.django_db
def test_an_imported_membership_counts_from_the_first_term_after_the_import(
    learner: User, robotics: Organization, fall: Term, spring: Term, settings: Any
) -> None:
    """Imported in fall with a join date before it: spring counts, and fall only by setting."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=1)
    both = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2, name="Both")
    membership = _member(robotics, learner, joined=datetime(2026, 8, 1, 12, tzinfo=UTC))
    _mark_imported(membership, on=datetime(2026, 9, 20, 12, tzinfo=UTC))

    assert evaluate_badges(today=fall.ends_on) == 0
    assert evaluate_badges(today=PAST_SPRING_MIDPOINT) == 1
    assert _awards(badge, learner)[0].evidence == {"term_ids": [str(spring.pk)]}

    settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES = True
    assert evaluate_badges(today=PAST_SPRING_MIDPOINT) == 1
    assert _awards(both, learner)[0].evidence == {"term_ids": [str(fall.pk), str(spring.pk)]}


@pytest.mark.django_db
@pytest.mark.parametrize("counts", [False, True])
def test_a_member_imported_as_left_never_earns_a_term(
    learner: User, robotics: Organization, fall: Term, spring: Term, settings: Any, counts: bool
) -> None:
    """The row says when it was imported, not when the student left, so no term is covered."""
    settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES = counts
    _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=1)
    membership = _member(
        robotics,
        learner,
        joined=datetime(2024, 1, 10, 12, tzinfo=UTC),
        state=Membership.State.LEFT,
    )
    _mark_imported(membership, on=datetime(2027, 1, 5, 12, tzinfo=UTC))

    assert evaluate_badges(today=PAST_SPRING_MIDPOINT) == 0


@pytest.mark.django_db
@pytest.mark.parametrize("past", [False, True])
def test_a_seat_on_an_imported_membership_counts_from_the_first_term_after_the_import(
    learner: User, robotics: Organization, fall: Term, spring: Term, settings: Any, past: bool
) -> None:
    badge = _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)

    def seat(term: Term) -> None:
        """Give the student a seat in a term, current or already ended."""
        Membership.objects.filter(user=learner).delete()
        OfficerTermRecord.objects.all().delete()
        membership = _seat(robotics, learner, term)
        if past:
            Membership.objects.filter(pk=membership.pk).update(
                role=Membership.Role.MEMBER, term=None, officer_title=""
            )
            OfficerTermRecord.objects.create(
                user=learner,
                organization=robotics,
                title="President",
                started_on=term.starts_on + timedelta(days=5),
                ended_on=term.starts_on + timedelta(days=20),
            )
        _mark_imported(membership, on=datetime(2026, 9, 20, 12, tzinfo=UTC))

    seat(fall)
    assert evaluate_badges(today=TODAY) == 0
    seat(spring)
    assert evaluate_badges(today=TODAY) == 1
    assert _awards(badge, learner)[0].evidence == {"term_ids": [str(spring.pk)]}

    BadgeAward.objects.all().delete()
    settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES = True
    seat(fall)
    assert evaluate_badges(today=TODAY) == 1


@pytest.mark.django_db
def test_a_member_who_joined_again_in_engage_earns_terms_like_anyone(
    learner: User, robotics: Organization, fall: Term
) -> None:
    """Imported in fall, but in the club through Engage from before the middle of the term."""
    _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=1, name="Member")
    _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1, name="Officer")
    membership = _seat(robotics, learner, fall)
    _mark_imported(membership, on=datetime(2026, 9, 20, 12, tzinfo=UTC))
    assert evaluate_badges(today=fall.ends_on) == 0

    Membership.objects.filter(pk=membership.pk).update(
        decision_at=datetime(2026, 10, 1, 12, tzinfo=UTC)
    )

    assert evaluate_badges(today=fall.ends_on) == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("started", "earned"), [(date(2026, 9, 25), 0), (date(2026, 10, 1), 1), (date(2026, 10, 5), 1)]
)
@pytest.mark.parametrize("waits", [False, True])
def test_a_past_seat_counts_as_imported_when_it_is_from_before_the_member_joined_again(
    learner: User, robotics: Organization, fall: Term, started: date, earned: int, waits: bool
) -> None:
    _badge(rule_type=BadgeClass.RuleType.OFFICER_TERM, rule_count=1)
    membership = _member(robotics, learner, joined=datetime(2026, 10, 1, 12, tzinfo=UTC))
    _mark_imported(membership, on=datetime(2026, 9, 20, 12, tzinfo=UTC))
    if waits:
        # They left once more, and asked to join. That request has no date yet.
        Membership.objects.filter(pk=membership.pk).update(
            state=Membership.State.PENDING, decision_at=None
        )
        earned = 0
    OfficerTermRecord.objects.create(
        user=learner,
        organization=robotics,
        title="President",
        started_on=started,
        ended_on=started + timedelta(days=5),
    )

    assert evaluate_badges(today=fall.ends_on) == earned


# ---------------------------------------------------------------------------
# Rule: club membership across terms (approximate)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_member_rule_active_since_fall_counts_both_terms(
    learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A member who joined in fall and is still active is a member in both terms."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2)
    _member(robotics, learner, joined=datetime(2026, 9, 10, 12, tzinfo=UTC))

    assert evaluate_badges(today=PAST_SPRING_MIDPOINT) == 1
    assert BadgeAward.objects.get(badge=badge, user=learner).evidence == {
        "term_ids": [str(fall.pk), str(spring.pk)]
    }


@pytest.mark.django_db
def test_member_rule_one_term_is_one_below_the_count(
    learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A member who joined in spring is in one term, which is one short of two."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2)
    _member(robotics, learner, joined=datetime(2027, 2, 1, 12, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_member_rule_a_left_membership_ends_on_its_last_change(
    learner: User, robotics: Organization, fall: Term, spring: Term
) -> None:
    """A member who left in fall covers fall only, so they are one term short of two."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2)
    _member(
        robotics,
        learner,
        joined=datetime(2026, 9, 10, 12, tzinfo=UTC),
        state=Membership.State.LEFT,
        changed=datetime(2026, 11, 20, 12, tzinfo=UTC),
    )

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_member_term_counts_only_when_the_membership_reaches_the_midpoint(
    robotics: Organization, fall: Term, spring: Term
) -> None:
    """A membership must cover a term's midpoint. Fall 2026 is halfway on 21 October."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=1)
    short = User.objects.create_user(email="short-member@example.edu")
    reaches = User.objects.create_user(email="midpoint-member@example.edu")
    left_before_midpoint = datetime(2026, 10, 20, 12, tzinfo=UTC)
    left_on_midpoint = datetime(2026, 10, 21, 12, tzinfo=UTC)
    _member(
        robotics,
        short,
        joined=datetime(2026, 9, 10, 12, tzinfo=UTC),
        state=Membership.State.LEFT,
        changed=left_before_midpoint,
    )
    _member(
        robotics,
        reaches,
        joined=datetime(2026, 9, 10, 12, tzinfo=UTC),
        state=Membership.State.LEFT,
        changed=left_on_midpoint,
    )

    assert evaluate_badges(today=TODAY) == 1
    assert _awards(badge, short) == []
    assert BadgeAward.objects.get(badge=badge, user=reaches).evidence == {
        "term_ids": [str(fall.pk)]
    }


@pytest.mark.django_db
def test_member_rule_removed_pending_and_course_memberships_never_count(
    learner: User, robotics: Organization, chess: Organization, fall: Term, spring: Term
) -> None:
    """Removed, pending and course-space memberships never count toward a member badge."""
    badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=1)
    _member(
        robotics,
        learner,
        joined=datetime(2026, 9, 10, 12, tzinfo=UTC),
        state=Membership.State.REMOVED,
    )
    Membership.objects.create(
        organization=chess,
        user=learner,
        role=Membership.Role.MEMBER,
        state=Membership.State.PENDING,
    )
    course = Organization.objects.create(
        slug="bio-101", name="Biology 101", kind=Organization.Kind.COURSE_SPACE, created_by=None
    )
    _member(course, learner, joined=datetime(2026, 9, 10, 12, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_member_rule_club_badge_needs_membership_of_that_club(
    learner: User, robotics: Organization, chess: Organization, fall: Term, spring: Term
) -> None:
    """A club badge counts memberships of that club, and a campus badge counts any club."""
    club_badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2, issuer=robotics)
    campus_badge = _badge(rule_type=BadgeClass.RuleType.MEMBER_TERMS, rule_count=2, name="Campus")
    _member(chess, learner, joined=datetime(2026, 9, 10, 12, tzinfo=UTC))

    evaluate_badges(today=PAST_SPRING_MIDPOINT)

    assert _awards(club_badge, learner) == []
    assert len(_awards(campus_badge, learner)) == 1


# ---------------------------------------------------------------------------
# Evaluator: idempotence, revocation, activity, accounts, notices
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_evaluation_is_idempotent(staff: User, learner: User, robotics: Organization) -> None:
    """Running the evaluator again gives nothing new: one award, one notice, one audit row."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 1
    assert evaluate_badges(today=TODAY) == 0
    assert evaluate_badges(today=TODAY) == 0

    assert len(_awards(badge, learner)) == 1
    assert (
        Notification.objects.filter(user=learner, kind=NotificationKind.BADGE_AWARDED).count() == 1
    )
    assert AuditEvent.objects.filter(action="badge_award.granted").count() == 1


@pytest.mark.django_db
def test_award_notifies_the_student_in_app_and_by_email(
    staff: User, learner: User, robotics: Organization
) -> None:
    """The student gets an inbox item that links to the record, and an email when they allow it."""
    _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, name="Robot regular")
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))

    evaluate_badges(today=TODAY)

    notice = Notification.objects.get(user=learner, kind=NotificationKind.BADGE_AWARDED)
    assert notice.title == "You earned Robot regular"
    assert notice.url == "/me/record"
    assert OutboundEmail.objects.filter(user=learner, kind=NotificationKind.BADGE_AWARDED).exists()


@pytest.mark.django_db
def test_revoked_award_is_never_given_again(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A revoked award stays revoked, and the evaluator never writes it again."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    evaluate_badges(today=TODAY)
    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert revoke_badge_award(staff, award) is True

    assert evaluate_badges(today=TODAY) == 0

    rows = _awards(badge, learner)
    assert len(rows) == 1
    assert rows[0].revoked_at is not None
    assert (
        Notification.objects.filter(user=learner, kind=NotificationKind.BADGE_AWARDED).count() == 1
    )


@pytest.mark.django_db
def test_club_badge_stops_awarding_once_its_club_is_archived(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A club's badge gives nothing once the club is archived. A campus badge still awards."""
    club_badge = _badge(
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, issuer=robotics
    )
    campus_badge = _badge(
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, name="Campus"
    )
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    Organization.objects.filter(pk=robotics.pk).update(status=Organization.Status.ARCHIVED)

    assert evaluate_badges(today=TODAY) == 1
    assert _awards(club_badge, learner) == []
    assert len(_awards(campus_badge, learner)) == 1


@pytest.mark.django_db
def test_voided_check_in_removes_the_award_it_earned_and_audits_the_removal(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Voiding the only check-in behind an award deletes the award, with an audit row."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    attendance = _attend(
        staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC)
    )
    assert evaluate_badges(today=TODAY) == 1
    award_pk = BadgeAward.objects.get(badge=badge, user=learner).pk

    void_attendance(staff, attendance)
    evaluate_badges(today=TODAY)

    assert not BadgeAward.objects.filter(pk=award_pk).exists()
    removed = AuditEvent.objects.get(action="badge_award.removed", object_id=str(award_pk))
    assert removed.changes == {"badge": "Regular", "reason": "check_in_voided"}


@pytest.mark.django_db
def test_student_earns_the_badge_again_after_an_honest_check_in(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A removed award is not a revocation, so a later real check-in earns the badge again."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    attendance = _attend(
        staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC)
    )
    evaluate_badges(today=TODAY)
    void_attendance(staff, attendance)
    evaluate_badges(today=TODAY)

    _attend(staff, robotics, learner, title="Again", starts=datetime(2026, 10, 8, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 1
    assert (
        BadgeAward.objects.filter(badge=badge, user=learner, revoked_at__isnull=True).count() == 1
    )


@pytest.mark.django_db
def test_removal_keeps_revoked_awards_and_awards_still_backed_by_enough_check_ins(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A revoked award is never deleted, and an award that still meets its count stays."""
    revoked_badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, name="Gone")
    kept_badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, name="Kept")
    voided = _attend(
        staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC)
    )
    _attend(staff, robotics, learner, title="Chess", starts=datetime(2026, 10, 8, tzinfo=UTC))
    evaluate_badges(today=TODAY)
    revoked = BadgeAward.objects.get(badge=revoked_badge, user=learner)
    assert revoke_badge_award(staff, revoked) is True

    void_attendance(staff, voided)
    evaluate_badges(today=TODAY)

    revoked.refresh_from_db()
    assert revoked.revoked_at is not None
    assert len(_awards(kept_badge, learner)) == 1


@pytest.mark.django_db
def test_inactive_badge_gives_no_new_awards(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Deactivating a badge stops new awards for it."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1, active=False)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))

    assert evaluate_badges(today=TODAY) == 0
    assert _awards(badge, learner) == []


@pytest.mark.django_db
def test_erased_and_inactive_students_never_receive_a_badge(
    staff: User, robotics: Organization
) -> None:
    """Accounts that are erased or deactivated are skipped by the evaluator."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    erased = User.objects.create_user(email="erased-badge@example.edu")
    inactive = User.objects.create_user(email="inactive-badge@example.edu")
    for person in (erased, inactive):
        _attend(staff, robotics, person, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    User.objects.filter(pk=erased.pk).update(deleted_at=timezone.now())
    User.objects.filter(pk=inactive.pk).update(is_active=False)

    assert evaluate_badges(today=TODAY) == 0
    assert BadgeAward.objects.filter(badge=badge).count() == 0


@pytest.mark.django_db
def test_attendance_evidence_is_given_only_when_the_count_is_reached(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A student with fewer counted check-ins than the badge needs gets no evidence at all."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    _attend(staff, robotics, learner, title="One", starts=datetime(2026, 10, 1, tzinfo=UTC))

    assert badge_services._attendance_evidence_for(badge, [learner.pk]) == {}


@pytest.mark.django_db
def test_evidence_keeps_only_the_ids_the_rule_needed(
    staff: User, learner: User, robotics: Organization
) -> None:
    """With more check-ins than the count, the evidence holds only the counted ones."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=2)
    for day in (1, 8, 15):
        _attend(
            staff,
            robotics,
            learner,
            title=f"Week {day}",
            starts=datetime(2026, 10, day, tzinfo=UTC),
        )

    evaluate_badges(today=TODAY)

    award = BadgeAward.objects.get(badge=badge, user=learner)
    assert len(award.evidence["attendance_ids"]) == 2


@pytest.mark.django_db
def test_daily_run_claims_each_campus_day_once(
    staff: User, learner: User, robotics: Organization
) -> None:
    """The daily step evaluates once per day. A second call that day does nothing."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))

    assert run_daily_badge_evaluation(today=TODAY) == 1
    assert run_daily_badge_evaluation(today=TODAY) == 0
    assert BadgeEvaluationRun.objects.filter(day=TODAY).count() == 1
    assert len(_awards(badge, learner)) == 1

    # The next day runs again and catches up with new data.
    other = User.objects.create_user(email="second-badge@example.edu")
    _attend(staff, robotics, other, title="Robots", starts=datetime(2026, 10, 2, tzinfo=UTC))

    assert run_daily_badge_evaluation(today=TODAY + timedelta(days=1)) == 1


@pytest.mark.django_db
def test_failed_pass_leaves_the_day_open_for_the_next_loop(
    staff: User, learner: User, robotics: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that fails outside any badge leaves the day open, so the next loop resumes it."""
    _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    original = badge_services._evaluate_pass

    def broken(day: date, *, limit: int | None) -> tuple[int, bool]:
        raise RuntimeError("database went away")

    monkeypatch.setattr(badge_services, "_evaluate_pass", broken)
    with pytest.raises(RuntimeError):
        run_daily_badge_evaluation(today=TODAY)
    assert BadgeEvaluationRun.objects.get(day=TODAY).finished_at is None

    monkeypatch.setattr(badge_services, "_evaluate_pass", original)
    assert run_daily_badge_evaluation(today=TODAY) == 1
    assert BadgeEvaluationRun.objects.get(day=TODAY).finished_at is not None


@pytest.mark.django_db
def test_a_failing_badge_does_not_stop_the_other_badges(
    staff: User,
    learner: User,
    robotics: Organization,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A badge that raises is logged. The other badges still award, and the day still finishes."""
    # The broken badge has the lower primary key, so it is evaluated first.
    broken = BadgeClass.objects.create(
        id=uuid.UUID(int=1),
        name="Broken",
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS,
        rule_count=1,
    )
    healthy = BadgeClass.objects.create(
        id=uuid.UUID(int=2),
        name="Healthy",
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS,
        rule_count=1,
    )
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))
    original = badge_services._award_once

    def flaky(badge: BadgeClass, user: User, evidence: dict[str, list[str]]) -> bool:
        if badge.pk == broken.pk:
            raise RuntimeError("boom")
        return original(badge, user, evidence)

    monkeypatch.setattr(badge_services, "_award_once", flaky)

    assert run_daily_badge_evaluation(today=TODAY) == 1
    assert len(_awards(healthy, learner)) == 1
    assert _awards(broken, learner) == []
    assert BadgeEvaluationRun.objects.get(day=TODAY).finished_at is not None
    assert str(broken.pk) in caplog.text


@pytest.mark.django_db
def test_management_command_evaluates_now(
    staff: User, learner: User, robotics: Organization
) -> None:
    """The command evaluates every active badge and reports the count."""
    _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(
        staff,
        robotics,
        learner,
        title="Robots",
        starts=timezone.now() - timedelta(days=1),
    )
    out = StringIO()

    call_command("engage_evaluate_badges", stdout=out)

    assert "Awarded 1 badge(s)." in out.getvalue()
    assert BadgeAward.objects.count() == 1


@pytest.mark.django_db
def test_worker_step_runs_the_daily_evaluation(
    staff: User, learner: User, robotics: Organization
) -> None:
    """The recovery and enqueue pass runs the badge evaluator for the current campus day."""
    _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(
        staff,
        robotics,
        learner,
        title="Robots",
        starts=timezone.now() - timedelta(days=1),
    )

    worker_module.recover_and_enqueue()

    assert BadgeAward.objects.filter(user=learner).count() == 1
    assert BadgeEvaluationRun.objects.filter(day=timezone.localdate()).exists()


# ---------------------------------------------------------------------------
# Staff writes: save and revoke are audited
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_records_the_creator_and_audits_the_change(
    staff: User, robotics: Organization
) -> None:
    """A new badge records its creator and writes one created audit row."""
    badge = BadgeClass(name="Robot regular", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS)

    save_badge_class(staff, badge, created=True)

    badge.refresh_from_db()
    assert badge.created_by == staff
    assert AuditEvent.objects.filter(action="badge_class.created", object_id=str(badge.pk)).exists()

    badge.rule_count = 3
    save_badge_class(staff, badge, created=False)

    updated = AuditEvent.objects.get(action="badge_class.updated", object_id=str(badge.pk))
    assert updated.changes == {"rule_count": [1, 3]}


@pytest.mark.django_db
def test_category_is_refused_for_rules_other_than_events(staff: User) -> None:
    """A category only makes sense for the checked-in events rule."""
    badge = BadgeClass(
        name="Officer",
        rule_type=BadgeClass.RuleType.OFFICER_TERM,
        rule_category=Event.Category.SPEAKER,
    )

    with pytest.raises(ValidationError):
        save_badge_class(staff, badge, created=True)
    assert not BadgeClass.objects.filter(name="Officer").exists()


@pytest.mark.django_db
def test_revoke_is_audited_once(staff: User, learner: User, robotics: Organization) -> None:
    """Revoking sets the time and audits once. A second revoke changes nothing."""
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    award = BadgeAward.objects.create(badge=badge, user=learner)

    assert revoke_badge_award(staff, award) is True
    assert revoke_badge_award(staff, award) is False

    award.refresh_from_db()
    assert award.revoked_at is not None
    assert award.is_revoked
    assert (
        AuditEvent.objects.filter(action="badge_award.revoked", object_id=str(award.pk)).count()
        == 1
    )


@pytest.mark.django_db
def test_replacing_the_image_releases_the_old_asset(staff: User, robotics: Organization) -> None:
    """The asset a badge stops using is marked orphaned, and the new one is kept."""
    old = _asset(robotics, "a" * 64)
    new = _asset(robotics, "b" * 64)
    MediaAsset.objects.filter(pk=new.pk).update(orphaned_at=timezone.now())
    badge = BadgeClass(name="Logo", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, image=old)
    save_badge_class(staff, badge, created=True)

    badge.image = new
    save_badge_class(staff, badge, created=False)

    old.refresh_from_db()
    new.refresh_from_db()
    assert old.orphaned_at is not None
    assert new.orphaned_at is None


@pytest.mark.django_db
def test_replacing_a_badge_image_keeps_a_logo_the_club_still_uses(
    staff: User, robotics: Organization
) -> None:
    """A badge that drops its image does not orphan a logo that is still the club's logo."""
    logo = _asset(robotics, "e" * 64)
    Organization.objects.filter(pk=robotics.pk).update(logo=logo)
    badge = BadgeClass(name="Logo", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, image=logo)
    save_badge_class(staff, badge, created=True)

    badge.image = None
    save_badge_class(staff, badge, created=False)

    logo.refresh_from_db()
    assert logo.orphaned_at is None


def _asset(club: Organization, digest: str) -> MediaAsset:
    """Create a stored logo asset row for a club without going through the upload service.

    Args:
        club: The club the asset belongs to.
        digest: A 64-character hash used as the stored name.

    Returns:
        The saved asset.
    """
    return MediaAsset.objects.create(
        kind=MediaAsset.Kind.ORG_LOGO,
        organization=club,
        file=f"{digest}.webp",
        content_type="image/webp",
        width=10,
        height=10,
        bytes=100,
        sha256=digest,
    )


@pytest.mark.django_db
def test_purge_keeps_an_image_that_a_badge_uses(robotics: Organization, staff: User) -> None:
    """An old logo used only by a badge survives the purge. An unused one is deleted."""
    now = timezone.now()
    used = _asset(robotics, "c" * 64)
    unused = _asset(robotics, "d" * 64)
    for asset in (used, unused):
        MediaAsset.objects.filter(pk=asset.pk).update(created_at=now - timedelta(days=90))
    save_badge_class(
        staff,
        BadgeClass(name="Logo", rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, image=used),
        created=True,
    )

    assert purge_unreferenced_media(now=now) == 1

    assert MediaAsset.objects.filter(pk=used.pk).exists()
    assert not MediaAsset.objects.filter(pk=unused.pk).exists()


# ---------------------------------------------------------------------------
# PostgreSQL: two evaluators at once give one award
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_concurrent_evaluators_give_one_award_one_notice_and_one_audit_row(
    staff: User, learner: User, robotics: Organization, race: Any
) -> None:
    """Two workers evaluating at once write one award, one inbox item and one audit row."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    badge = _badge(rule_type=BadgeClass.RuleType.ATTENDED_EVENTS, rule_count=1)
    _attend(staff, robotics, learner, title="Robots", starts=datetime(2026, 10, 1, tzinfo=UTC))

    outcomes = race(
        partial(evaluate_badges, today=TODAY),
        partial(evaluate_badges, today=TODAY),
    )

    assert all(outcome is None for outcome in outcomes), outcomes
    assert len(_awards(badge, learner)) == 1
    assert (
        Notification.objects.filter(user=learner, kind=NotificationKind.BADGE_AWARDED).count() == 1
    )
    assert AuditEvent.objects.filter(action="badge_award.granted").count() == 1
