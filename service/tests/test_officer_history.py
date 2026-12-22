"""Past officer roles: a seat is kept when it is cleared, and the involvement record shows it."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.organizations.models import Membership, OfficerTermRecord, Organization, Term
from engage.organizations.services import (
    appoint_officer,
    build_involvement_record,
    create_membership_for_staff,
    create_organization,
    end_expired_officer_terms,
    leave_membership,
    remove_member,
    remove_officer_role,
)


@pytest.fixture(autouse=True)
def _clock_in_fall(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the clock inside Fall 2026, so the fixed term dates never expire."""
    monkeypatch.setattr("django.utils.timezone.now", lambda: datetime(2026, 10, 1, 12, tzinfo=UTC))


@pytest.fixture
def staff(db: Any) -> User:
    """Return a staff user who appoints and demotes officers."""
    return User.objects.create_user(
        email="hist-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student who holds the seat."""
    return User.objects.create_user(email="hist-learner@example.edu", display_name="Ada Lovelace")


@pytest.fixture
def fall(db: Any) -> Term:
    """Return Fall 2026, from 24 August to 18 December inclusive."""
    return Term.objects.create(
        name="Fall 2026", starts_on=date(2026, 8, 24), ends_on=date(2026, 12, 18)
    )


@pytest.fixture
def robotics(staff: User) -> Organization:
    """Return a club for the seats."""
    return create_organization(staff, slug="robotics", name="Robotics")


def _officer_membership(
    staff: User,
    club: Organization,
    user: User,
    *,
    title: str,
    term: Term | None = None,
    started_on: date = date(2026, 9, 1),
) -> Membership:
    """Make an active member an officer and pin the seat's start to a fixed day.

    Args:
        staff: Actor appointing the officer.
        club: The club.
        user: The student taking the seat.
        title: The seat's title.
        term: The term the seat is held for, or None.
        started_on: The day the seat started, set after appointment.

    Returns:
        The officer membership.
    """
    membership = create_membership_for_staff(staff, club, user)
    appoint_officer(staff, membership, title=title, term=term)
    Membership.objects.filter(pk=membership.pk).update(starts_on=started_on)
    membership.refresh_from_db()
    return membership


def _past_roles(record: Any) -> list[dict[str, Any]]:
    """Return every past officer role on a record, with the term it sits under.

    Args:
        record: An InvolvementRecord.

    Returns:
        One dict per role, holding the term name and the role.
    """
    return [
        {"term": group["name"], **role}
        for group in record["terms"]
        for role in group["officer_roles"]
    ]


@pytest.mark.django_db
def test_term_end_demotion_keeps_the_past_role_on_the_record(
    staff: User, learner: User, fall: Term, robotics: Organization
) -> None:
    """When a term ends, the officer is demoted, and the seat stays on the record under its term."""
    membership = _officer_membership(staff, robotics, learner, title="Treasurer", term=fall)

    assert end_expired_officer_terms(today=date(2026, 12, 20)) == 1

    membership.refresh_from_db()
    assert membership.role == Membership.Role.MEMBER
    seat = OfficerTermRecord.objects.get(user=learner, organization=robotics)
    assert seat.title == "Treasurer"
    assert seat.started_on == date(2026, 9, 1)
    # The check ran two days after the term ended, so the seat ends on the term's last day.
    assert seat.ended_on == date(2026, 12, 18)
    assert _past_roles(build_involvement_record(learner)) == [
        {
            "term": "Fall 2026",
            "organization_name": "Robotics",
            "organization_slug": "robotics",
            "position_title": "Treasurer",
            "started_on": date(2026, 9, 1),
            "ended_on": date(2026, 12, 18),
        }
    ]


@pytest.mark.django_db
def test_staff_demotion_keeps_the_past_role_on_the_record(
    staff: User, learner: User, fall: Term, robotics: Organization
) -> None:
    """A staff demotion keeps the seat, and the record places it by the seat's start day."""
    membership = _officer_membership(staff, robotics, learner, title="President")

    remove_officer_role(staff, membership)

    roles = _past_roles(build_involvement_record(learner))
    assert len(roles) == 1
    assert roles[0]["term"] == "Fall 2026"
    assert roles[0]["position_title"] == "President"
    assert roles[0]["started_on"] == date(2026, 9, 1)


@pytest.mark.django_db
def test_leaving_while_an_officer_keeps_the_seat(
    staff: User, learner: User, fall: Term, robotics: Organization
) -> None:
    """Leaving while in office keeps the seat on the record, though the leave clears it."""
    other = User.objects.create_user(email="hist-other@example.edu", display_name="Other")
    _officer_membership(staff, robotics, other, title="Secretary")
    membership = _officer_membership(staff, robotics, learner, title="Treasurer")

    leave_membership(learner, membership)

    membership.refresh_from_db()
    assert membership.state == Membership.State.LEFT
    assert membership.officer_title == ""
    roles = _past_roles(build_involvement_record(learner))
    assert [role["position_title"] for role in roles] == ["Treasurer"]


@pytest.mark.django_db
def test_reappointing_a_sitting_officer_keeps_the_seat_they_leave(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Moving a sitting officer to another seat keeps the seat they held until then."""
    membership = _officer_membership(staff, robotics, learner, title="Treasurer")

    appoint_officer(staff, Membership.objects.get(pk=membership.pk), title="President")

    seats = list(
        OfficerTermRecord.objects.filter(user=learner).values_list(
            "title", "started_on", "ended_on"
        )
    )
    assert seats == [("Treasurer", date(2026, 9, 1), timezone.localdate())]
    membership.refresh_from_db()
    assert membership.officer_title == "President"


@pytest.mark.django_db
def test_reappointing_to_the_same_seat_writes_no_past_role(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Appointing an officer to the seat they already hold writes no past role."""
    membership = _officer_membership(staff, robotics, learner, title="Treasurer")

    appoint_officer(staff, Membership.objects.get(pk=membership.pk), title="Treasurer")

    assert not OfficerTermRecord.objects.filter(user=learner).exists()


def _titleless_officer(staff: User, club: Organization, user: User) -> Membership:
    """Make a staff-created officer with no title, position, term or end date.

    Args:
        staff: Campus staff user who creates the membership.
        club: The club.
        user: The student taking the seat.

    Returns:
        The officer membership, which holds no seat fields.
    """
    return create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)


@pytest.mark.django_db
def test_staff_created_officer_is_dated_from_the_day_they_were_made_an_officer(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A staff-created officer has a start day, so a titleless seat is still dated."""
    membership = _titleless_officer(staff, robotics, learner)

    assert membership.starts_on == timezone.localdate()


@pytest.mark.django_db
def test_leaving_as_a_titleless_officer_keeps_the_seat(
    staff: User, learner: User, robotics: Organization
) -> None:
    """An officer with no title still has a past role when they leave."""
    other = User.objects.create_user(email="hist-titleless-other@example.edu", display_name="Other")
    _titleless_officer(staff, robotics, other)
    membership = _titleless_officer(staff, robotics, learner)

    leave_membership(learner, membership)

    assert OfficerTermRecord.objects.filter(user=learner).count() == 1
    assert len(_past_roles(build_involvement_record(learner))) == 1


@pytest.mark.django_db
def test_removing_a_titleless_officer_keeps_the_seat(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Staff removing an officer with no title keep that officer's past role on the record."""
    membership = _titleless_officer(staff, robotics, learner)

    remove_member(staff, membership)

    assert OfficerTermRecord.objects.filter(user=learner).count() == 1


@pytest.mark.django_db
def test_demoting_a_titleless_officer_keeps_the_seat(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Staff demoting an officer with no title keep that officer's past role on the record."""
    membership = _titleless_officer(staff, robotics, learner)

    remove_officer_role(staff, membership)

    assert OfficerTermRecord.objects.filter(user=learner).count() == 1


@pytest.mark.django_db
def test_erasing_a_titleless_officer_leaves_no_past_role(
    staff: User, learner: User, robotics: Organization
) -> None:
    """Erasure deletes the past role of an officer with no title, though it writes one first."""
    other = User.objects.create_user(email="hist-erase-titleless@example.edu", display_name="Other")
    _titleless_officer(staff, robotics, other)
    _titleless_officer(staff, robotics, learner)

    erase_user(learner, reason="gdpr_transient")

    assert not OfficerTermRecord.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_a_past_seat_sits_under_its_own_term_even_when_its_start_day_is_outside_it(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A past seat sits under its own term, so a term whose dates later changed keeps its seats."""
    today = timezone.localdate()
    current = Term.objects.create(
        name="Current term",
        starts_on=today - timedelta(days=30),
        ends_on=today + timedelta(days=60),
    )
    membership = _officer_membership(
        staff, robotics, learner, title="Treasurer", term=current, started_on=date(2025, 1, 10)
    )

    remove_officer_role(staff, membership)

    assert [role["term"] for role in _past_roles(build_involvement_record(learner))] == [
        "Current term"
    ]


@pytest.mark.django_db
def test_a_seat_whose_term_has_not_started_is_not_recorded(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A seat for a term that has not begun was never held, so no past role is written."""
    today = timezone.localdate()
    upcoming = Term.objects.create(
        name="Upcoming term",
        starts_on=today + timedelta(days=20),
        ends_on=today + timedelta(days=120),
    )
    membership = _officer_membership(staff, robotics, learner, title="Treasurer", term=upcoming)

    remove_officer_role(staff, membership)

    assert not OfficerTermRecord.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_a_term_end_check_that_runs_late_dates_the_past_role_to_the_term_end(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A term-end check that runs after the term ends dates the past role to the term's last day."""
    today = timezone.localdate()
    ending = Term.objects.create(
        name="Ending term",
        starts_on=today - timedelta(days=30),
        ends_on=today + timedelta(days=10),
    )
    _officer_membership(
        staff,
        robotics,
        learner,
        title="Treasurer",
        term=ending,
        started_on=today - timedelta(days=30),
    )

    assert end_expired_officer_terms(today=today + timedelta(days=15)) == 1

    seat = OfficerTermRecord.objects.get(user=learner, organization=robotics)
    assert seat.ended_on == today + timedelta(days=10)


@pytest.mark.django_db
def test_removing_an_ordinary_member_writes_no_past_role(
    staff: User, learner: User, robotics: Organization
) -> None:
    """A plain member has no seat, so removing them writes no past role."""
    membership = create_membership_for_staff(staff, robotics, learner)

    remove_member(staff, membership)

    assert not OfficerTermRecord.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_erasure_deletes_past_roles_and_the_export_lists_their_dates(
    staff: User, learner: User, fall: Term, robotics: Organization
) -> None:
    """The export lists a past role's title and dates. Erasure deletes every past role."""
    other = User.objects.create_user(email="hist-erase-other@example.edu", display_name="Other")
    _officer_membership(staff, robotics, other, title="Secretary")
    demoted = _officer_membership(staff, robotics, learner, title="Treasurer", term=fall)
    remove_officer_role(staff, demoted)
    # Re-appointed to a second seat: still in office when erased. The erasure clears this seat,
    # and the cleared seat must not leave a row behind.
    appoint_officer(staff, Membership.objects.get(organization=robotics, user=learner), title="VP")

    exported = export_user_data(learner)["officer_term_records"]
    assert [entry["title"] for entry in exported] == ["Treasurer"]
    assert set(exported[0]) == {
        "id",
        "organization_id",
        "title",
        "started_on",
        "ended_on",
        "created_at",
    }
    assert exported[0]["started_on"] == "2026-09-01"

    erase_user(learner, reason="gdpr_transient")

    assert not OfficerTermRecord.objects.filter(user=learner).exists()


@pytest.mark.django_db
def test_a_seat_without_a_start_day_is_dated_from_when_its_role_was_set(
    staff: User, learner: User, fall: Term, robotics: Organization
) -> None:
    """With no start day, the past role is dated from when the officer role was set, not joining."""
    membership = _officer_membership(staff, robotics, learner, title="Secretary")
    Membership.objects.filter(pk=membership.pk).update(
        starts_on=None,
        role_changed_at=datetime(2026, 9, 14, 12, tzinfo=UTC),
        decision_at=datetime(2026, 8, 30, 12, tzinfo=UTC),
    )

    remove_officer_role(staff, membership)

    assert OfficerTermRecord.objects.get(user=learner).started_on == date(2026, 9, 14)
