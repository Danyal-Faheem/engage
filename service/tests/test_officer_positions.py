"""Officer positions: who may read and change them, one primary contact, titles and deletion."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.api.serializers import OfficerPositionSerializer
from engage.audit.models import AuditEvent
from engage.organizations.models import Membership, OfficerPosition, Organization, Term
from engage.organizations.services import (
    admin_update_membership,
    appoint_officer,
    archive_organization,
    create_membership_for_staff,
    create_officer_position,
    create_organization,
    delete_officer_position,
    list_officer_positions,
    remove_member,
    remove_officer_role,
    update_officer_position,
)
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user."""
    return User.objects.create_user(email="d3-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club."""
    return create_organization(staff, slug="d3-club", name="D3 Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    """An officer of the club, with no position yet."""
    user = User.objects.create_user(email="d3-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    """An ordinary member of the club."""
    user = User.objects.create_user(email="d3-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


@pytest.fixture
def president(staff: User, club: Organization) -> OfficerPosition:
    """A President position that is not the primary contact."""
    return create_officer_position(staff, club, title="President", sort=1)


def _positions_url(club: Organization) -> str:
    """Return the positions collection URL for a club."""
    return f"/api/v1/organizations/{club.pk}/positions/"


def _position_url(club: Organization, position: OfficerPosition) -> str:
    """Return one position's URL under a club."""
    return f"{_positions_url(club)}{position.pk}/"


def _hold(membership_user: User, club: Organization, position: OfficerPosition) -> Membership:
    """Seat a user in a position the way the appointment path will, for the position tests."""
    membership = Membership.objects.get(organization=club, user=membership_user)
    Membership.objects.filter(pk=membership.pk).update(
        position=position, officer_title=position.title
    )
    membership.refresh_from_db()
    return membership


@pytest.mark.django_db
def test_staff_create_and_officers_read_while_members_are_refused(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    member: User,
) -> None:
    created = api.post(
        _positions_url(club),
        {"title": "Treasurer", "sort": 2, "handover_notes": "Bank login is in the shared drive."},
        format="json",
        **auth_header_for_user(staff),
    )
    assert created.status_code == 201
    assert created.json()["title"] == "Treasurer"
    assert created.json()["is_primary_contact"] is False

    listed = api.get(_positions_url(club), **auth_header_for_user(officer))
    assert listed.status_code == 200
    titles = [row["title"] for row in listed.json()]
    assert titles == ["Treasurer"]
    assert listed.json()[0]["handover_notes"].startswith("Bank login")

    assert api.get(_positions_url(club), **auth_header_for_user(member)).status_code == 403
    assert api.get(_positions_url(club)).status_code in (401, 403)


@pytest.mark.django_db
def test_officers_cannot_add_or_rename_positions_but_can_edit_handover_notes(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    president: OfficerPosition,
) -> None:
    add = api.post(
        _positions_url(club), {"title": "Chair"}, format="json", **auth_header_for_user(officer)
    )
    assert add.status_code == 403

    rename = api.patch(
        _position_url(club, president),
        {"title": "Chair"},
        format="json",
        **auth_header_for_user(officer),
    )
    assert rename.status_code == 403

    notes = api.patch(
        _position_url(club, president),
        {"handover_notes": "Book the room by the first week."},
        format="json",
        **auth_header_for_user(officer),
    )
    assert notes.status_code == 200
    assert notes.json()["handover_notes"] == "Book the room by the first week."
    assert notes.json()["title"] == "President"


@pytest.mark.django_db
def test_only_one_position_can_be_the_primary_contact(
    staff: User, club: Organization, president: OfficerPosition
) -> None:
    secretary = create_officer_position(staff, club, title="Secretary", is_primary_contact=True)
    assert OfficerPosition.objects.get(pk=secretary.pk).is_primary_contact is True

    # Making the President the contact clears the flag on the Secretary, in the same write.
    update_officer_position(staff, president, is_primary_contact=True)

    flags = dict(
        OfficerPosition.objects.filter(organization=club).values_list("title", "is_primary_contact")
    )
    assert flags == {"President": True, "Secretary": False}


@pytest.mark.django_db
def test_the_database_refuses_a_second_primary_contact(staff: User, club: Organization) -> None:
    from django.db import IntegrityError, transaction

    create_officer_position(staff, club, title="Chair", is_primary_contact=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        OfficerPosition.objects.create(
            organization=club, title="Vice chair", is_primary_contact=True
        )


@pytest.mark.django_db
def test_titles_are_unique_within_a_club_ignoring_case(staff: User, club: Organization) -> None:
    create_officer_position(staff, club, title="President")
    with pytest.raises(ValidationError, match="already has this title"):
        create_officer_position(staff, club, title="  president ")

    other = create_organization(staff, slug="d3-other", name="D3 Other")
    assert create_officer_position(staff, other, title="President").pk is not None


@pytest.mark.django_db
def test_deleting_a_held_position_is_refused_until_the_seat_is_empty(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    president: OfficerPosition,
) -> None:
    membership = _hold(officer, club, president)

    refused = api.delete(_position_url(club, president), **auth_header_for_user(staff))
    assert refused.status_code == 400
    assert OfficerPosition.objects.filter(pk=president.pk).exists()
    with pytest.raises(ValidationError, match="Officers hold this position"):
        delete_officer_position(staff, president)

    remove_officer_role(staff, membership)
    deleted = api.delete(_position_url(club, president), **auth_header_for_user(staff))
    assert deleted.status_code == 204
    assert not OfficerPosition.objects.filter(pk=president.pk).exists()


@pytest.mark.django_db
def test_officers_cannot_delete_positions(
    api: APIClient, club: Organization, officer: User, president: OfficerPosition
) -> None:
    response = api.delete(_position_url(club, president), **auth_header_for_user(officer))

    assert response.status_code == 403
    assert OfficerPosition.objects.filter(pk=president.pk).exists()


@pytest.mark.django_db
def test_renaming_a_position_retitles_the_officer_who_holds_it(
    staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    membership = _hold(officer, club, president)

    update_officer_position(staff, president, title="Chair")

    membership.refresh_from_db()
    assert membership.officer_title == "Chair"


@pytest.mark.django_db
def test_removing_an_officer_clears_the_whole_seat(
    staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    membership = _hold(officer, club, president)

    remove_officer_role(staff, membership)

    membership.refresh_from_db()
    assert membership.role == Membership.Role.MEMBER
    assert membership.position is None
    assert membership.officer_title == ""


@pytest.mark.django_db
def test_removing_a_member_from_the_club_clears_the_seat_too(
    staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    membership = _hold(officer, club, president)

    remove_member(staff, membership)

    membership.refresh_from_db()
    assert membership.position is None
    assert membership.officer_title == ""


@pytest.mark.django_db
def test_handover_edits_and_position_changes_are_audited_with_the_right_action(
    staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    update_officer_position(officer, president, handover_notes="Keys are in the blue box.")
    handover = AuditEvent.objects.get(action="officer_position.handover_updated")
    assert handover.actor == officer
    assert handover.organization == club
    assert handover.changes == {"handover_notes": [0, len("Keys are in the blue box.")]}
    assert "Keys are in the blue box." not in str(handover.changes)

    update_officer_position(staff, president, sort=5)
    changed = AuditEvent.objects.get(action="officer_position.updated")
    assert changed.actor == staff
    assert changed.changes == {"sort": [1, 5]}


@pytest.mark.django_db
def test_officer_of_another_club_cannot_reach_these_positions(
    api: APIClient, staff: User, club: Organization, president: OfficerPosition
) -> None:
    other = create_organization(staff, slug="d3-elsewhere", name="Elsewhere")
    rival = User.objects.create_user(email="d3-rival@example.edu")
    create_membership_for_staff(staff, other, rival, role=Membership.Role.OFFICER)

    response = api.patch(
        _position_url(club, president),
        {"handover_notes": "Mine now."},
        format="json",
        **auth_header_for_user(rival),
    )

    assert response.status_code == 403
    with pytest.raises(PermissionDenied):
        update_officer_position(rival, president, handover_notes="Mine now.")
    wrong_club = api.patch(
        f"/api/v1/organizations/{other.pk}/positions/{president.pk}/",
        {"handover_notes": "Mine now."},
        format="json",
        **auth_header_for_user(rival),
    )
    assert wrong_club.status_code == 404


@pytest.mark.django_db
def test_archived_clubs_and_course_spaces_refuse_position_writes(
    staff: User, club: Organization
) -> None:
    course = Organization.objects.create(
        slug="d3-course", name="D3 course", kind=Organization.Kind.COURSE_SPACE, created_by=staff
    )
    with pytest.raises(ValidationError, match="are for clubs"):
        create_officer_position(staff, course, title="Chair")

    archive_organization(staff, club)
    with pytest.raises(ValidationError, match="Archived clubs"):
        create_officer_position(staff, club, title="Chair")


@pytest.mark.django_db
def test_clubs_are_still_not_deletable_through_the_api(api: APIClient, staff: User) -> None:
    club = create_organization(staff, slug="d3-keep", name="Keep me")

    response = api.delete(f"/api/v1/organizations/{club.pk}/", **auth_header_for_user(staff))

    assert response.status_code == 405
    assert Organization.objects.filter(pk=club.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_primary_contact_writes_leave_exactly_one_primary(
    race: Any, staff: User
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    club = create_organization(staff, slug="d3-race", name="Race club")
    first = create_officer_position(staff, club, title="First")
    second = create_officer_position(staff, club, title="Second")

    outcomes = race(
        partial(update_officer_position, staff, first, is_primary_contact=True),
        partial(update_officer_position, staff, second, is_primary_contact=True),
    )

    assert all(outcome is None for outcome in outcomes), outcomes
    primaries = OfficerPosition.objects.filter(organization=club, is_primary_contact=True)
    assert primaries.count() == 1


@pytest.fixture
def running_term(db: None) -> Term:
    """A term that is running today, with about two months left."""
    today = timezone.localdate()
    return Term.objects.create(
        name="Running term",
        starts_on=today - timedelta(days=10),
        ends_on=today + timedelta(days=60),
    )


@pytest.mark.django_db
def test_appointing_into_a_position_uses_its_title_and_the_term_end(
    api: APIClient,
    staff: User,
    club: Organization,
    member: User,
    president: OfficerPosition,
    running_term: Term,
) -> None:
    response = api.post(
        f"/api/v1/organizations/{club.pk}/appoint-officer/",
        {"user_id": str(member.pk), "position": str(president.pk), "term": str(running_term.pk)},
        format="json",
        **auth_header_for_user(staff),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "officer"
    assert body["officer_title"] == "President"
    assert body["term_ends_on"] == running_term.ends_on.isoformat()
    membership = Membership.objects.get(organization=club, user=member)
    assert membership.position == president
    assert membership.term == running_term
    assert membership.starts_on == timezone.localdate()

    roster = api.get(f"/api/v1/organizations/{club.pk}/members/", **auth_header_for_user(staff))
    row = next(r for r in roster.json() if r["user"]["id"] == str(member.pk))
    assert row["term_ends_on"] == running_term.ends_on.isoformat()


@pytest.mark.django_db
def test_a_seat_ends_on_its_own_date_or_else_the_terms_last_day(
    staff: User, club: Organization, member: User, running_term: Term
) -> None:
    membership = appoint_officer(
        staff, Membership.objects.get(organization=club, user=member), term=running_term
    )
    assert membership.term_ends_on == running_term.ends_on

    own_end = timezone.localdate() + timedelta(days=5)
    membership = appoint_officer(
        staff, membership, title="Stand-in", term=running_term, ends_on=own_end
    )
    assert membership.term_ends_on == own_end
    assert membership.officer_title == "Stand-in"


@pytest.mark.django_db
def test_a_seat_cannot_be_given_an_end_that_has_already_passed(
    staff: User, club: Organization, member: User
) -> None:
    membership = Membership.objects.get(organization=club, user=member)
    yesterday = timezone.localdate() - timedelta(days=1)

    with pytest.raises(ValidationError, match="cannot be in the past"):
        appoint_officer(staff, membership, ends_on=yesterday)

    ended = Term.objects.create(
        name="Ended term",
        starts_on=yesterday - timedelta(days=30),
        ends_on=yesterday,
    )
    with pytest.raises(ValidationError, match="cannot be in the past"):
        appoint_officer(staff, membership, term=ended)
    membership.refresh_from_db()
    assert membership.role == Membership.Role.MEMBER


@pytest.mark.django_db
def test_a_position_and_a_free_text_title_cannot_be_given_together(
    staff: User, club: Organization, member: User, president: OfficerPosition
) -> None:
    membership = Membership.objects.get(organization=club, user=member)

    with pytest.raises(ValidationError, match="not both"):
        appoint_officer(staff, membership, title="Captain", position=president)


@pytest.mark.django_db
def test_a_position_from_another_club_is_refused_at_appointment(
    api: APIClient, staff: User, club: Organization, member: User
) -> None:
    other = create_organization(staff, slug="d3-away", name="Away club")
    foreign = create_officer_position(staff, other, title="Captain")

    response = api.post(
        f"/api/v1/organizations/{club.pk}/appoint-officer/",
        {"user_id": str(member.pk), "position": str(foreign.pk)},
        format="json",
        **auth_header_for_user(staff),
    )

    assert response.status_code == 400
    assert Membership.objects.get(organization=club, user=member).role == Membership.Role.MEMBER
    with pytest.raises(ValidationError, match="does not belong to this club"):
        appoint_officer(
            staff, Membership.objects.get(organization=club, user=member), position=foreign
        )


@pytest.mark.django_db
def test_only_campus_staff_appoint_officers(
    api: APIClient, club: Organization, officer: User, member: User, president: OfficerPosition
) -> None:
    response = api.post(
        f"/api/v1/organizations/{club.pk}/appoint-officer/",
        {"user_id": str(member.pk), "position": str(president.pk)},
        format="json",
        **auth_header_for_user(officer),
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_admin_cannot_retitle_a_seated_officer_away_from_its_position(
    staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    membership = _hold(officer, club, president)

    with pytest.raises(ValidationError, match="position sets the title"):
        admin_update_membership(
            staff,
            membership,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            officer_title="Something else",
        )

    # Saving the form with the title it already shows is not a change, so it still works.
    unchanged = admin_update_membership(
        staff,
        membership,
        role=Membership.Role.OFFICER,
        state=Membership.State.ACTIVE,
        officer_title="President",
    )
    assert unchanged.position == president


@pytest.mark.django_db
def test_positions_flag_only_the_seat_the_viewer_holds(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    president: OfficerPosition,
) -> None:
    create_officer_position(staff, club, title="Treasurer", sort=2)
    _hold(officer, club, president)

    listed = api.get(_positions_url(club), **auth_header_for_user(officer)).json()
    flags = {row["title"]: row["held_by_me"] for row in listed}
    assert flags == {"President": True, "Treasurer": False}

    staff_view = api.get(_positions_url(club), **auth_header_for_user(staff)).json()
    assert {row["held_by_me"] for row in staff_view} == {False}

    renamed = api.patch(
        _position_url(club, president),
        {"handover_notes": "Ask the treasurer first."},
        format="json",
        **auth_header_for_user(officer),
    ).json()
    assert renamed["held_by_me"] is True


@pytest.mark.django_db
def test_managers_see_every_holder_of_a_position_and_when_each_seat_ends(
    api: APIClient,
    staff: User,
    club: Organization,
    officer: User,
    member: User,
    president: OfficerPosition,
    running_term: Term,
) -> None:
    today = timezone.localdate()
    User.objects.filter(pk=officer.pk).update(display_name="Ana Ruiz")
    User.objects.filter(pk=member.pk).update(display_name="Sam Lee")
    ana = Membership.objects.get(organization=club, user=officer)
    sam = Membership.objects.get(organization=club, user=member)
    appoint_officer(staff, ana, position=president, term=running_term)
    # A seat whose last day has passed still gives officer access until it is ended, so it shows.
    appoint_officer(staff, sam, position=president)
    Membership.objects.filter(pk=sam.pk).update(ends_on=today - timedelta(days=1))
    create_officer_position(staff, club, title="Treasurer", sort=2)

    rows = api.get(_positions_url(club), **auth_header_for_user(officer)).json()

    assert {row["title"]: row["holders"] for row in rows} == {
        "President": [
            {
                "membership_id": str(ana.pk),
                "display_name": "Ana Ruiz",
                "term_id": str(running_term.pk),
                "ends_on": running_term.ends_on.isoformat(),
            },
            {
                "membership_id": str(sam.pk),
                "display_name": "Sam Lee",
                "term_id": None,
                "ends_on": (today - timedelta(days=1)).isoformat(),
            },
        ],
        "Treasurer": [],
    }


@pytest.mark.django_db
def test_a_holder_without_a_name_is_shown_by_email(
    api: APIClient, staff: User, club: Organization, officer: User, president: OfficerPosition
) -> None:
    _hold(officer, club, president)

    def shown() -> str:
        rows = api.get(_positions_url(club), **auth_header_for_user(staff)).json()
        return str(rows[0]["holders"][0]["display_name"])

    assert shown() == "d3-officer@example.edu"
    User.objects.filter(pk=officer.pk).update(email=None)
    assert shown() == ""


@pytest.mark.django_db
def test_listing_positions_takes_the_same_queries_for_any_number_of_holders(
    settings: Any,
    staff: User,
    club: Organization,
    officer: User,
    running_term: Term,
    django_assert_num_queries: Any,
) -> None:
    settings.ENGAGE_OFFICER_APPOINTMENTS = "primary_contact"

    def seat(count: int) -> None:
        for _ in range(count):
            n = Membership.objects.filter(organization=club).count()
            user = User.objects.create_user(email=f"d3-holder-{n}@example.edu")
            position = create_officer_position(staff, club, title=f"Seat {n}")
            appoint_officer(
                staff,
                create_membership_for_staff(staff, club, user),
                position=position,
                term=running_term,
            )

    for count in (1, 5):
        seat(count)
        # The viewer's own right to appoint, the positions, and their holders.
        with django_assert_num_queries(3):
            rows = OfficerPositionSerializer(
                list_officer_positions(club, viewer=officer), many=True
            ).data
        assert all(row["holders"] for row in rows)
