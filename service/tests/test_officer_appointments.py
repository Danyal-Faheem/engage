"""Who may appoint a club's officers and end their seats, under both campus settings."""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.organizations.models import Membership, OfficerPosition, Organization, Term
from engage.organizations.services import (
    appoint_officer,
    archive_organization,
    can_appoint_officers,
    create_membership_for_staff,
    create_officer_position,
    create_organization,
    needs_primary_contact,
    remove_officer_role,
    update_officer_position,
)
from test_api import auth_header_for_user


class Cast:
    """A club with a primary contact, an ordinary officer and a member, and the staff user."""

    def __init__(self) -> None:
        """Create the people, the club, its two positions and their holders."""
        self.staff = User.objects.create_user(email="seat-staff@example.edu", is_staff=True)
        self.club = create_organization(self.staff, slug="appointments", name="Appointments Club")
        self.president = create_officer_position(
            self.staff, self.club, title="President", sort=1, is_primary_contact=True
        )
        self.treasurer = create_officer_position(self.staff, self.club, title="Treasurer", sort=2)
        self.contact = self.join("contact")
        self.officer = self.join("officer")
        self.member = self.join("member")
        appoint_officer(self.staff, self.seat(self.contact), position=self.president)
        appoint_officer(self.staff, self.seat(self.officer), position=self.treasurer)

    def join(self, name: str) -> User:
        """Create a user who is an active member of the club."""
        user = User.objects.create_user(email=f"seat-{name}@example.edu", display_name=name.title())
        create_membership_for_staff(self.staff, self.club, user)
        return user

    def seat(self, user: User) -> Membership:
        """Return a fresh copy of a user's membership in the club."""
        return Membership.objects.get(organization=self.club, user=user)


@pytest.fixture
def cast(db: None) -> Cast:
    """The club and the people in it."""
    return Cast()


@pytest.fixture
def contact_appoints(settings: Any) -> None:
    """Let the primary contact appoint officers."""
    settings.ENGAGE_OFFICER_APPOINTMENTS = "primary_contact"


def _headers(cast: Cast, actor: str) -> dict[str, str]:
    """Return the request headers that sign the named actor in."""
    if actor == "anonymous":
        return {}
    if actor == "token":
        _, raw = issue_api_token(cast.staff, name="Reporting", scopes=[ApiScope.READ_ORGANIZATIONS])
        return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
    if actor == "outsider":
        return auth_header_for_user(User.objects.create_user(email="seat-outsider@example.edu"))
    user: User = getattr(cast, actor)
    return auth_header_for_user(user)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mode", "actor", "changes", "sees_holders"),
    [
        ("staff", "staff", True, True),
        ("staff", "contact", False, True),
        ("staff", "officer", False, True),
        ("staff", "member", False, False),
        ("staff", "outsider", False, False),
        ("staff", "anonymous", False, False),
        ("staff", "token", False, False),
        ("primary_contact", "staff", True, True),
        ("primary_contact", "contact", True, True),
        ("primary_contact", "officer", False, True),
        ("primary_contact", "member", False, False),
        ("primary_contact", "outsider", False, False),
        ("primary_contact", "anonymous", False, False),
        ("primary_contact", "token", False, False),
    ],
)
def test_who_may_appoint_end_and_see_holders(
    settings: Any, cast: Cast, mode: str, actor: str, changes: bool, sees_holders: bool
) -> None:
    settings.ENGAGE_OFFICER_APPOINTMENTS = mode
    candidate, seated = cast.join("candidate"), cast.join("seated")
    appoint_officer(cast.staff, cast.seat(seated), title="Webmaster")
    headers = _headers(cast, actor)
    api = APIClient()
    base = f"/api/v1/organizations/{cast.club.pk}"

    appointed = api.post(
        f"{base}/appoint-officer/",
        {"membership_id": str(cast.seat(candidate).pk), "officer_title": "Host"},
        format="json",
        **headers,
    )
    ended = api.post(
        f"{base}/remove-officer/",
        {"membership_id": str(cast.seat(seated).pk)},
        format="json",
        **headers,
    )
    positions = api.get(f"{base}/positions/", **headers)

    refused = {401, 403}
    assert (appointed.status_code == 200) if changes else (appointed.status_code in refused)
    assert (ended.status_code == 200) if changes else (ended.status_code in refused)
    assert cast.seat(candidate).is_officer is changes
    assert cast.seat(seated).is_officer is not changes
    if sees_holders:
        holders = {row["title"]: row["holders"] for row in positions.json()}
        assert [holder["display_name"] for holder in holders["President"]] == ["Contact"]
    else:
        assert positions.status_code in refused
        assert "Contact" not in positions.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["appoint-officer", "remove-officer"])
def test_an_api_token_cannot_change_a_membership(cast: Cast, path: str) -> None:
    membership = cast.seat(cast.officer)

    response = APIClient().post(
        f"/api/v1/memberships/{membership.pk}/{path}/", {}, format="json", **_headers(cast, "token")
    )

    assert response.status_code in {401, 403}
    assert cast.seat(cast.officer).position == cast.treasurer


@pytest.mark.django_db
def test_refusals_keep_their_wording_by_default_and_name_the_contact_when_enabled(
    settings: Any, cast: Cast
) -> None:
    membership = cast.seat(cast.member)
    with pytest.raises(PermissionDenied, match=r"^Only campus staff can appoint officers\.$"):
        appoint_officer(cast.contact, membership, title="Host")
    with pytest.raises(PermissionDenied, match=r"^Only campus staff can change officer roles\.$"):
        remove_officer_role(cast.contact, cast.seat(cast.officer))

    settings.ENGAGE_OFFICER_APPOINTMENTS = "primary_contact"
    with pytest.raises(PermissionDenied, match="staff and the club's primary contact can appoint"):
        appoint_officer(cast.officer, membership, title="Host")


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_the_primary_contact_runs_the_other_seats_and_is_the_audited_actor(cast: Cast) -> None:
    appoint_officer(cast.contact, cast.seat(cast.member), position=cast.treasurer)
    remove_officer_role(cast.contact, cast.seat(cast.officer))

    assert cast.seat(cast.member).position == cast.treasurer
    assert not cast.seat(cast.officer).is_officer
    rows = AuditEvent.objects.filter(action="membership.role_changed", actor=cast.contact)
    assert {row.actor_kind for row in rows} == {AuditEvent.ActorKind.USER}
    assert rows.count() == 2


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
@pytest.mark.parametrize("viewset", ["organizations", "memberships"])
@pytest.mark.parametrize(
    "seat",
    [
        {"officer_title": "Chair for life"},
        {"position": "president", "ends_on": "2999-01-01"},
        {"position": "treasurer"},
        {},
        None,
    ],
    ids=["retitle", "extend", "move", "re-appoint", "end"],
)
def test_the_primary_contact_cannot_change_their_own_seat_by_any_route(
    cast: Cast, viewset: str, seat: dict[str, str] | None
) -> None:
    own = cast.seat(cast.contact)
    before = Membership.objects.filter(pk=own.pk).values().get()
    path = "remove-officer" if seat is None else "appoint-officer"
    target = cast.club.pk if viewset == "organizations" else own.pk
    body = {"membership_id": str(own.pk), **(seat or {})}
    if "position" in body:
        body["position"] = str(getattr(cast, body["position"]).pk)

    response = APIClient().post(
        f"/api/v1/{viewset}/{target}/{path}/",
        body,
        format="json",
        **auth_header_for_user(cast.contact),
    )

    assert response.status_code == 403
    assert "your own seat" in response.json()["detail"]
    assert Membership.objects.filter(pk=own.pk).values().get() == before


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_only_staff_change_who_holds_the_primary_contact_seat(cast: Cast) -> None:
    co_contact = cast.join("co-contact")
    with pytest.raises(PermissionDenied, match="primary contact seat"):
        appoint_officer(cast.contact, cast.seat(co_contact), position=cast.president)

    # A position can have two holders. Neither contact may end or move the other one's seat.
    appoint_officer(cast.staff, cast.seat(co_contact), position=cast.president)
    with pytest.raises(PermissionDenied, match="primary contact seat"):
        remove_officer_role(cast.contact, cast.seat(co_contact))
    with pytest.raises(PermissionDenied, match="primary contact seat"):
        appoint_officer(cast.contact, cast.seat(co_contact), position=cast.treasurer)
    assert cast.seat(co_contact).position == cast.president

    remove_officer_role(cast.staff, cast.seat(co_contact))
    remove_officer_role(cast.staff, cast.seat(cast.contact))
    appoint_officer(cast.staff, cast.seat(cast.member), position=cast.president)
    assert can_appoint_officers(cast.member, cast.club)


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_a_position_that_became_the_primary_contact_is_refused_from_a_stale_copy(
    cast: Cast,
) -> None:
    stale = OfficerPosition.objects.get(pk=cast.treasurer.pk)
    co_contact = cast.join("co-contact")
    appoint_officer(cast.staff, cast.seat(cast.contact), position=cast.treasurer)
    update_officer_position(cast.staff, cast.treasurer, is_primary_contact=True)
    assert stale.is_primary_contact is False

    with pytest.raises(PermissionDenied, match="primary contact seat"):
        appoint_officer(cast.contact, cast.seat(co_contact), position=stale)


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_the_primary_contact_cannot_move_the_flag_and_loses_control_when_staff_do(
    cast: Cast,
) -> None:
    for position in (cast.president, cast.treasurer):
        response = APIClient().patch(
            f"/api/v1/organizations/{cast.club.pk}/positions/{position.pk}/",
            {"is_primary_contact": not position.is_primary_contact},
            format="json",
            **auth_header_for_user(cast.contact),
        )
        assert response.status_code == 403

    update_officer_position(cast.staff, cast.treasurer, is_primary_contact=True)

    assert not can_appoint_officers(cast.contact, cast.club)
    assert can_appoint_officers(cast.officer, cast.club)


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
@pytest.mark.parametrize("source", ["own_end", "term_end"])
def test_a_seat_past_its_last_day_gives_no_control_before_the_daily_job_runs(
    cast: Cast, source: str
) -> None:
    today = timezone.localdate()
    seat = Membership.objects.filter(pk=cast.seat(cast.contact).pk)

    def end_on(day: Any) -> None:
        if source == "own_end":
            seat.update(ends_on=day)
            return
        term, _ = Term.objects.update_or_create(
            name="Autumn", defaults={"starts_on": today - timedelta(days=90), "ends_on": day}
        )
        seat.update(term=term)

    end_on(today)
    assert can_appoint_officers(cast.contact, cast.club)
    assert not needs_primary_contact(cast.club)

    end_on(today - timedelta(days=1))
    assert cast.seat(cast.contact).is_officer
    assert not can_appoint_officers(cast.contact, cast.club)
    assert needs_primary_contact(cast.club)
    with pytest.raises(PermissionDenied):
        appoint_officer(cast.contact, cast.seat(cast.member), title="Host")


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_a_later_own_end_keeps_the_seat_after_its_term_ends(cast: Cast) -> None:
    today = timezone.localdate()
    ended = Term.objects.create(
        name="Past term", starts_on=today - timedelta(days=90), ends_on=today - timedelta(days=1)
    )
    Membership.objects.filter(pk=cast.seat(cast.contact).pk).update(
        term=ended, ends_on=today + timedelta(days=5)
    )

    assert can_appoint_officers(cast.contact, cast.club)


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_only_staff_seat_someone_under_a_term_that_has_ended(cast: Cast) -> None:
    # Badges count officer terms, so a contact could otherwise write a friend a history.
    today = timezone.localdate()
    ended = Term.objects.create(
        name="Past term", starts_on=today - timedelta(days=90), ends_on=today - timedelta(days=1)
    )
    # A term still counts as current on its last day.
    current = Term.objects.create(
        name="This term", starts_on=today - timedelta(days=30), ends_on=today
    )

    with pytest.raises(ValidationError, match="That term has ended"):
        appoint_officer(cast.contact, cast.seat(cast.member), term=ended, ends_on=today)
    assert not cast.seat(cast.member).is_officer

    appoint_officer(cast.contact, cast.seat(cast.member), term=current)
    assert appoint_officer(cast.staff, cast.seat(cast.member), term=ended, ends_on=today).is_officer


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_a_vacant_primary_contact_seat_leaves_appointments_to_staff(cast: Cast) -> None:
    remove_officer_role(cast.staff, cast.seat(cast.contact))

    for user in (cast.contact, cast.officer, cast.member):
        assert not can_appoint_officers(user, cast.club)
    assert can_appoint_officers(cast.staff, cast.club)


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_a_primary_contact_has_no_say_in_another_club(cast: Cast) -> None:
    other = create_organization(cast.staff, slug="appointments-other", name="Other Club")
    membership = create_membership_for_staff(cast.staff, other, cast.member)

    with pytest.raises(PermissionDenied):
        appoint_officer(cast.contact, membership, title="Host")


@pytest.mark.django_db
@pytest.mark.usefixtures("contact_appoints")
def test_archived_clubs_and_course_spaces_stay_with_staff(cast: Cast) -> None:
    space = Organization.objects.create(
        slug="appointments-space",
        name="Space",
        kind=Organization.Kind.COURSE_SPACE,
        created_by=cast.staff,
    )
    lead = create_membership_for_staff(
        cast.staff, space, cast.contact, role=Membership.Role.OFFICER, officer_title="Instructor"
    )
    # The services never seat a course space officer in a position, so this row is forced.
    forced = OfficerPosition.objects.create(
        organization=space, title="Instructor", is_primary_contact=True
    )
    Membership.objects.filter(pk=lead.pk).update(position=forced)
    assert not can_appoint_officers(cast.contact, space)
    assert not needs_primary_contact(space)

    archive_organization(cast.staff, cast.club)
    cast.club.refresh_from_db()
    assert not can_appoint_officers(cast.contact, cast.club)
    with pytest.raises(PermissionDenied):
        remove_officer_role(cast.contact, cast.seat(cast.officer))
    with pytest.raises(ValidationError, match="Archived organizations"):
        appoint_officer(cast.staff, cast.seat(cast.member), title="Host")
    assert not remove_officer_role(cast.staff, cast.seat(cast.officer)).is_officer


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mode", "vacant", "actor", "can_appoint", "needs_contact"),
    [
        ("staff", False, "staff", True, False),
        ("staff", True, "contact", False, False),
        ("staff", True, "officer", False, False),
        ("primary_contact", False, "staff", True, False),
        ("primary_contact", False, "contact", True, False),
        ("primary_contact", False, "officer", False, False),
        ("primary_contact", False, "member", False, False),
        ("primary_contact", True, "staff", True, True),
        ("primary_contact", True, "officer", False, True),
        ("primary_contact", True, "member", False, False),
    ],
)
def test_the_club_page_tells_each_viewer_what_they_may_do(
    settings: Any,
    cast: Cast,
    mode: str,
    vacant: bool,
    actor: str,
    can_appoint: bool,
    needs_contact: bool,
) -> None:
    settings.ENGAGE_OFFICER_APPOINTMENTS = mode
    if vacant:
        remove_officer_role(cast.staff, cast.seat(cast.contact))

    body = (
        APIClient().get(f"/api/v1/organizations/{cast.club.slug}/", **_headers(cast, actor)).json()
    )

    assert body["can_appoint_officers"] is can_appoint
    assert body["needs_primary_contact"] is needs_contact


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mode", "actor", "expected"),
    [
        ("staff", "staff", {"President": True, "Treasurer": True}),
        ("staff", "contact", {"President": False, "Treasurer": False}),
        ("primary_contact", "staff", {"President": True, "Treasurer": True}),
        ("primary_contact", "contact", {"President": False, "Treasurer": True}),
        ("primary_contact", "officer", {"President": False, "Treasurer": False}),
    ],
)
def test_each_position_says_whether_the_viewer_may_fill_it(
    settings: Any, cast: Cast, mode: str, actor: str, expected: dict[str, bool]
) -> None:
    settings.ENGAGE_OFFICER_APPOINTMENTS = mode

    rows = (
        APIClient()
        .get(f"/api/v1/organizations/{cast.club.pk}/positions/", **_headers(cast, actor))
        .json()
    )

    assert {row["title"]: row["can_appoint"] for row in rows} == expected


@pytest.mark.django_db(transaction=True)
def test_a_contact_who_loses_the_seat_mid_request_cannot_appoint(settings: Any, race: Any) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    settings.ENGAGE_OFFICER_APPOINTMENTS = "primary_contact"
    cast = Cast()
    ended = threading.Event()

    def staff_end_the_seat() -> None:
        with transaction.atomic():
            remove_officer_role(cast.staff, cast.seat(cast.contact))
            ended.set()
            # Hold the club lock while the contact's request arrives and still sees its old seat.
            time.sleep(0.5)

    def contact_appoints_a_friend() -> None:
        assert ended.wait(timeout=5)
        appoint_officer(cast.contact, cast.seat(cast.member), title="Host")

    staff_result, contact_result = race(staff_end_the_seat, contact_appoints_a_friend)

    assert staff_result is None
    assert isinstance(contact_result, PermissionDenied)
    assert not cast.seat(cast.member).is_officer
