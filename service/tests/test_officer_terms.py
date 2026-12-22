"""Officer terms that end: demotion, notices to the officer and campus staff, and repeat runs."""

from __future__ import annotations

from datetime import date, timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.jobs import worker as worker_module
from engage.notifications.models import Notification, NotificationKind
from engage.organizations import services as org_services
from engage.organizations.models import Membership, Organization, Term
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_officer_position,
    create_organization,
    end_expired_officer_terms,
)


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user, who gets the digest of clubs left without officers."""
    return User.objects.create_user(email="d4-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """A club with one officer."""
    return create_organization(staff, slug="d4-club", name="D4 Club")


def _officer(staff: User, club: Organization, email: str) -> User:
    """Make a new user an officer of a club, with no end date."""
    user = User.objects.create_user(email=email)
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


def _seat(user: User, club: Organization, **fields: Any) -> Membership:
    """Give an officer a seat with the given end date, term or origin, bypassing the appointment.

    The appointment refuses a seat that has already ended, so these tests write the seat directly.
    """
    membership = Membership.objects.get(organization=club, user=user)
    Membership.objects.filter(pk=membership.pk).update(officer_title="President", **fields)
    membership.refresh_from_db()
    return membership


@pytest.mark.django_db
def test_a_seat_that_ended_is_ended_and_its_holder_is_told(staff: User, club: Organization) -> None:
    today = timezone.localdate()
    officer = _officer(staff, club, "d4-ended@example.edu")
    membership = _seat(officer, club, ends_on=today - timedelta(days=1))

    assert end_expired_officer_terms(today=today) == 1

    membership.refresh_from_db()
    assert membership.role == Membership.Role.MEMBER
    assert membership.officer_title == ""
    assert membership.ends_on is None
    notice = Notification.objects.get(user=officer, kind=NotificationKind.OFFICER_TERM_ENDED)
    assert notice.organization == club
    assert "D4 Club" in notice.body
    audit = AuditEvent.objects.get(action="membership.role_changed", object_id=str(membership.pk))
    assert audit.actor is None
    assert audit.actor_kind == AuditEvent.ActorKind.SYSTEM
    assert audit.changes["reason"] == "term_ended"
    assert audit.changes["role"] == ["officer", "member"]


@pytest.mark.django_db
def test_a_seat_runs_through_its_last_day(staff: User, club: Organization) -> None:
    officer = _officer(staff, club, "d4-last-day@example.edu")
    last_day = timezone.localdate() + timedelta(days=3)
    _seat(officer, club, ends_on=last_day)

    assert end_expired_officer_terms(today=last_day) == 0
    assert Membership.objects.get(organization=club, user=officer).role == "officer"

    assert end_expired_officer_terms(today=last_day + timedelta(days=1)) == 1
    assert Membership.objects.get(organization=club, user=officer).role == "member"


@pytest.mark.django_db
def test_a_seat_without_its_own_end_follows_its_term(staff: User, club: Organization) -> None:
    today = timezone.localdate()
    old_term = Term.objects.create(
        name="Old term", starts_on=today - timedelta(days=90), ends_on=today - timedelta(days=1)
    )
    follows_term = _officer(staff, club, "d4-term@example.edu")
    _seat(follows_term, club, term=old_term)

    own_end_is_later = _officer(staff, club, "d4-own-end@example.edu")
    _seat(
        own_end_is_later,
        club,
        term=old_term,
        ends_on=today + timedelta(days=30),
    )

    assert end_expired_officer_terms(today=today) == 1
    assert Membership.objects.get(organization=club, user=follows_term).role == "member"
    assert Membership.objects.get(organization=club, user=own_end_is_later).role == "officer"


@pytest.mark.django_db
def test_an_imported_seat_that_ends_leaves_the_membership_marked_imported(
    staff: User, club: Organization
) -> None:
    today = timezone.localdate()
    officer = _officer(staff, club, "d4-imported@example.edu")
    membership = _seat(
        officer, club, ends_on=today - timedelta(days=1), origin=Membership.Origin.IMPORTED
    )

    assert end_expired_officer_terms(today=today) == 1

    membership.refresh_from_db()
    assert membership.role == Membership.Role.MEMBER
    assert membership.origin == Membership.Origin.IMPORTED


@pytest.mark.django_db
def test_a_seat_with_no_end_and_no_term_is_left_alone(staff: User, club: Organization) -> None:
    officer = _officer(staff, club, "d4-open@example.edu")

    assert end_expired_officer_terms(today=date(2099, 1, 1)) == 0
    assert Membership.objects.get(organization=club, user=officer).role == "officer"


@pytest.mark.django_db
def test_a_club_left_with_no_officers_is_named_to_campus_staff_once(
    staff: User, club: Organization
) -> None:
    today = timezone.localdate()
    ended = _officer(staff, club, "d4-alone@example.edu")
    _seat(ended, club, ends_on=today - timedelta(days=1))

    second_club = create_organization(staff, slug="d4-second", name="D4 Second")
    stays = _officer(staff, second_club, "d4-stays@example.edu")
    _seat(stays, second_club, ends_on=today + timedelta(days=30))
    leaves = _officer(staff, second_club, "d4-leaves@example.edu")
    _seat(leaves, second_club, ends_on=today - timedelta(days=1))

    assert end_expired_officer_terms(today=today) == 2

    digests = Notification.objects.filter(user=staff, kind=NotificationKind.OFFICER_TERM_ENDED)
    assert digests.count() == 1
    digest = digests.get()
    assert digest.title == "Clubs with no officers"
    assert "D4 Club" in digest.body
    assert "D4 Second" not in digest.body


@pytest.mark.django_db
def test_a_second_run_demotes_nothing_and_notifies_nothing_again(
    staff: User, club: Organization
) -> None:
    today = timezone.localdate()
    officer = _officer(staff, club, "d4-repeat@example.edu")
    _seat(officer, club, ends_on=today - timedelta(days=1))

    assert end_expired_officer_terms(today=today) == 1
    assert end_expired_officer_terms(today=today) == 0

    assert (
        Notification.objects.filter(user=officer, kind=NotificationKind.OFFICER_TERM_ENDED).count()
        == 1
    )
    assert (
        Notification.objects.filter(user=staff, kind=NotificationKind.OFFICER_TERM_ENDED).count()
        == 1
    )


@pytest.mark.django_db
def test_a_roster_sync_owned_officer_is_pinned_to_manual_when_the_term_ends(
    staff: User, club: Organization
) -> None:
    today = timezone.localdate()
    officer = _officer(staff, club, "d4-synced@example.edu")
    _seat(
        officer,
        club,
        ends_on=today - timedelta(days=1),
        origin=Membership.Origin.SYNC,
    )

    end_expired_officer_terms(today=today)

    membership = Membership.objects.get(organization=club, user=officer)
    assert membership.origin == Membership.Origin.MANUAL
    assert membership.role == "member"


@pytest.mark.django_db
def test_one_failing_officer_does_not_stop_the_others(
    staff: User, club: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = timezone.localdate()
    broken = _officer(staff, club, "d4-broken@example.edu")
    _seat(broken, club, ends_on=today - timedelta(days=1))
    other_club = create_organization(staff, slug="d4-other", name="D4 Other")
    fine = _officer(staff, other_club, "d4-fine@example.edu")
    _seat(fine, other_club, ends_on=today - timedelta(days=1))
    broken_pk = Membership.objects.get(organization=club, user=broken).pk
    real = org_services._end_officer_term

    def flaky(pk: object, day: date) -> Organization | None:
        if pk == broken_pk:
            raise RuntimeError("simulated failure")
        return real(pk, day)  # type: ignore[arg-type]

    monkeypatch.setattr(org_services, "_end_officer_term", flaky)

    assert end_expired_officer_terms(today=today) == 1
    assert Membership.objects.get(organization=club, user=broken).role == "officer"
    assert Membership.objects.get(organization=other_club, user=fine).role == "member"


@pytest.mark.django_db
def test_the_worker_loop_ends_expired_terms(staff: User, club: Organization) -> None:
    officer = _officer(staff, club, "d4-worker@example.edu")
    _seat(officer, club, ends_on=timezone.localdate() - timedelta(days=1))

    worker_module.recover_and_enqueue()

    assert Membership.objects.get(organization=club, user=officer).role == "member"


@pytest.mark.django_db(transaction=True)
def test_two_workers_ending_the_same_seat_demote_and_notify_once(race: Any, staff: User) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    today = timezone.localdate()
    club = create_organization(staff, slug="d4-race", name="D4 Race")
    officer = _officer(staff, club, "d4-race-officer@example.edu")
    _seat(officer, club, ends_on=today - timedelta(days=1))

    outcomes = race(
        partial(end_expired_officer_terms, today=today),
        partial(end_expired_officer_terms, today=today),
    )

    assert all(outcome is None for outcome in outcomes), outcomes
    assert Membership.objects.get(organization=club, user=officer).role == "member"
    assert (
        Notification.objects.filter(user=officer, kind=NotificationKind.OFFICER_TERM_ENDED).count()
        == 1
    )


@pytest.mark.django_db
def test_the_digest_lists_inactive_clubs_but_not_archived_ones(
    staff: User, club: Organization
) -> None:
    """An archived club cannot take officers, so the digest does not ask staff to appoint any."""
    today = timezone.localdate()
    archived = create_organization(staff, slug="d4-archived", name="D4 Archived")
    gone = _officer(staff, archived, "d4-gone@example.edu")
    _seat(gone, archived, ends_on=today - timedelta(days=1))
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)
    lapsed = _officer(staff, club, "d4-lapsed@example.edu")
    _seat(lapsed, club, ends_on=today - timedelta(days=1))
    Organization.objects.filter(pk=club.pk).update(status=Organization.Status.INACTIVE)

    assert end_expired_officer_terms(today=today) == 2

    digest = Notification.objects.get(user=staff, kind=NotificationKind.OFFICER_TERM_ENDED)
    assert "D4 Club" in digest.body
    assert "D4 Archived" not in digest.body


def _course_space(staff: User, slug: str) -> Organization:
    """A course space, whose seats belong to the LMS sync and never end by a club's term rules."""
    return Organization.objects.create(
        slug=slug, name=slug.title(), kind=Organization.Kind.COURSE_SPACE, created_by=staff
    )


@pytest.mark.django_db
def test_the_end_of_a_term_never_demotes_a_course_space_officer(staff: User) -> None:
    today = timezone.localdate()
    space = _course_space(staff, "d4-space-ends")
    holder = _officer(staff, space, "d4-space-holder@example.edu")
    membership = _seat(holder, space, ends_on=today - timedelta(days=1))

    assert end_expired_officer_terms(today=today) == 0

    membership.refresh_from_db()
    assert membership.role == Membership.Role.OFFICER
    assert not AuditEvent.objects.filter(action="membership.role_changed").exists()


@pytest.mark.django_db
def test_a_course_space_takes_an_officer_title_but_no_term_end_or_position(
    staff: User, club: Organization
) -> None:
    today = timezone.localdate()
    space = _course_space(staff, "d4-space-appoint")
    member = create_membership_for_staff(
        staff, space, User.objects.create_user(email="d4-space-member@example.edu")
    )
    term = Term.objects.create(
        name="D4 Term", starts_on=today - timedelta(days=5), ends_on=today + timedelta(days=60)
    )
    position = create_officer_position(staff, club, title="President")

    with pytest.raises(ValidationError, match="Course spaces take an officer title only"):
        appoint_officer(staff, member, term=term)
    with pytest.raises(ValidationError, match="Course spaces take an officer title only"):
        appoint_officer(staff, member, ends_on=today + timedelta(days=30))
    with pytest.raises(ValidationError, match="Course spaces take an officer title only"):
        appoint_officer(staff, member, position=position)
    member.refresh_from_db()
    assert member.role == Membership.Role.MEMBER

    appointed = appoint_officer(staff, member, title="Teaching assistant")
    assert appointed.role == Membership.Role.OFFICER
    assert appointed.officer_title == "Teaching assistant"
