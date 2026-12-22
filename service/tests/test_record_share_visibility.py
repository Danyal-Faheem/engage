"""What a shared involvement record leaves out: unlisted clubs and members-only events."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from rest_framework.test import APIClient

from badge_support import earn_badge
from engage.accounts.models import User
from engage.events.models import Event
from engage.events.services import (
    add_co_host,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.organizations.models import (
    Membership,
    OfficerTermRecord,
    Organization,
    RecordShare,
    Term,
)
from engage.organizations.services import (
    create_membership_for_staff,
    create_organization,
    create_record_share,
)

SHARES_PATH = "/api/v1/me/record/shares/"
MY_RECORD_PATH = "/api/v1/me/record/"
LISTED = Organization.Visibility.LISTED
UNLISTED = Organization.Visibility.UNLISTED
# Every text that only the unlisted club puts on the record.
HIDDEN_TEXTS = (
    "Quiet Circle",
    "quiet-circle",
    "Current Quiet Lead",
    "Past Quiet Lead",
    "Quiet Gathering",
    "Quiet Badge",
)


@pytest.fixture
def staff(db: Any) -> User:
    """Return a staff user who creates clubs and events."""
    return User.objects.create_user(
        email="vis-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student who shares a record."""
    return User.objects.create_user(email="vis-learner@example.edu", display_name="Ada Lovelace")


def _club(staff: User, learner: User, name: str, *, visibility: str = LISTED) -> Organization:
    """Create a club with the learner as an active member.

    Args:
        staff: Actor creating the club and the membership.
        learner: The new member.
        name: Club name, also used for the slug.
        visibility: Listed or unlisted.

    Returns:
        The new club.
    """
    club = create_organization(
        staff, slug=name.lower().replace(" ", "-"), name=name, visibility=visibility
    )
    create_membership_for_staff(staff, club, learner)
    return club


def _attend(
    staff: User,
    club: Organization,
    learner: User,
    title: str,
    *,
    audience: str = Event.Audience.CAMPUS,
) -> Event:
    """Publish an event and check the learner in to it.

    Args:
        staff: Actor creating the event and checking in.
        club: The owning club.
        learner: The attendee.
        title: Event title.
        audience: Campus or members only.

    Returns:
        The attended event.
    """
    soon = timezone.now() + timedelta(days=3)
    event = create_event(
        staff,
        club,
        title=title,
        starts_at=soon,
        ends_at=soon + timedelta(hours=1),
        audience=audience,
    )
    publish_event(staff, event)
    check_in_registration(staff, register_for_event(event, learner), checked_in_at=soon)
    return event


@pytest.fixture
def quiet_circle(staff: User, learner: User) -> Organization:
    """Return an unlisted club that has put one of everything on the learner's record.

    The learner has a current and a past officer seat, a checked-in campus event and a badge.
    """
    club = _club(staff, learner, "Quiet Circle", visibility=UNLISTED)
    Membership.objects.filter(organization=club, user=learner).update(
        role=Membership.Role.OFFICER, officer_title="Current Quiet Lead"
    )
    OfficerTermRecord.objects.create(
        user=learner,
        organization=club,
        title="Past Quiet Lead",
        started_on=date(2025, 9, 1),
        ended_on=date(2025, 12, 18),
    )
    _attend(staff, club, learner, "Quiet Gathering")
    earn_badge(learner, name="Quiet Badge", issuer=club)
    return club


def _open_share(learner: User, **choice: bool) -> Any:
    """Make a link and open it with no session.

    Args:
        learner: The student who shares.
        **choice: ``include_unlisted``, or nothing for the default.

    Returns:
        The public response.
    """
    raw_token, _ = create_record_share(learner, expires_in_days=30, **choice)
    response = APIClient().get(f"/api/v1/record/{raw_token}/")
    assert response.status_code == 200
    return response


def _titles(response: Any) -> list[str]:
    """Return the event titles on a record response, in order.

    Args:
        response: The own or the public record response.

    Returns:
        The titles across all term groups.
    """
    return [event["title"] for term in response.json()["terms"] for event in term["events"]]


def _club_names(response: Any) -> list[str]:
    """Return the club names in a record response's club rows, in order.

    Args:
        response: The own or the public record response.

    Returns:
        The names across all term groups.
    """
    return [
        club["organization_name"] for term in response.json()["terms"] for club in term["clubs"]
    ]


@pytest.mark.django_db
def test_a_default_link_names_nothing_from_an_unlisted_club(
    staff: User, learner: User, quiet_circle: Organization
) -> None:
    """Only the listed club is left, and no text from the unlisted club is anywhere in the body."""
    robotics = _club(staff, learner, "Robotics")
    _attend(staff, robotics, learner, "Build Night")

    response = _open_share(learner)

    body = response.content.decode()
    assert [text for text in HIDDEN_TEXTS if text in body] == []
    assert _club_names(response) == ["Robotics"]
    assert _titles(response) == ["Build Night"]
    assert "unlisted" not in body


@pytest.mark.django_db
def test_a_link_that_includes_unlisted_clubs_shows_them(
    learner: User, quiet_circle: Organization
) -> None:
    """With the choice on, the club, both seats, the event and the badge all show."""
    body = _open_share(learner, include_unlisted=True).content.decode()

    # A shared record never carries a slug, whatever the choice.
    assert [text for text in HIDDEN_TEXTS if text not in body] == ["quiet-circle"]


@pytest.mark.django_db
def test_a_record_with_only_hidden_items_looks_like_an_empty_one(
    learner: User, quiet_circle: Organization
) -> None:
    """Every key and value matches an empty record, so nothing says that items were left out."""
    newcomer = User.objects.create_user(email="vis-new@example.edu", display_name="Ada Lovelace")

    assert _open_share(learner).json() == _open_share(newcomer).json()


@pytest.mark.django_db
def test_a_term_with_only_hidden_items_is_left_out(
    staff: User, learner: User, quiet_circle: Organization
) -> None:
    """The past term held only the unlisted club's seat, so its heading is gone too."""
    Term.objects.create(name="Fall 2025", starts_on=date(2025, 8, 24), ends_on=date(2025, 12, 18))
    _club(staff, learner, "Robotics")

    assert "Fall 2025" in _open_share(learner, include_unlisted=True).content.decode()
    assert "Fall 2025" not in _open_share(learner).content.decode()


@pytest.mark.django_db
def test_members_only_events_are_hidden_and_their_listed_club_stays(
    staff: User, learner: User
) -> None:
    """A listed club stays, with its campus events and without its members-only ones."""
    robotics = _club(staff, learner, "Robotics")
    _attend(staff, robotics, learner, "Open Build Night")
    _attend(staff, robotics, learner, "Committee Dinner", audience=Event.Audience.MEMBER)

    default = _open_share(learner)
    assert _club_names(default) == ["Robotics"]
    assert _titles(default) == ["Open Build Night"]
    everything = _open_share(learner, include_unlisted=True)
    assert sorted(_titles(everything)) == ["Committee Dinner", "Open Build Night"]


@pytest.mark.django_db
def test_the_owning_club_decides_for_a_co_hosted_event(
    staff: User, learner: User, quiet_circle: Organization
) -> None:
    """A listed club's event stays and never names its unlisted co-host. The reverse is hidden."""
    robotics = _club(staff, learner, "Robotics")
    add_co_host(staff, _attend(staff, robotics, learner, "Robot Fair"), quiet_circle)
    add_co_host(staff, Event.objects.get(title="Quiet Gathering"), robotics)

    response = _open_share(learner)

    assert _titles(response) == ["Robot Fair"]
    assert "Quiet" not in response.content.decode()


@pytest.mark.django_db
def test_an_archived_club_follows_its_visibility(
    staff: User, learner: User, quiet_circle: Organization
) -> None:
    """Archiving is not hiding: a listed club stays as history, and an unlisted one stays out."""
    robotics = _club(staff, learner, "Robotics")
    _attend(staff, robotics, learner, "Finale")
    earn_badge(learner, name="Robotics Badge", issuer=robotics)
    Organization.objects.filter(pk__in=[robotics.pk, quiet_circle.pk]).update(
        status=Organization.Status.ARCHIVED
    )

    response = _open_share(learner)

    assert _club_names(response) == ["Robotics"]
    assert _titles(response) == ["Finale"]
    assert [badge["name"] for badge in response.json()["badges"]] == ["Robotics Badge"]


@pytest.mark.django_db
def test_campus_wide_badges_stay(learner: User, quiet_circle: Organization) -> None:
    """A campus-wide badge has no club, so it is on the link beside the listed clubs' badges."""
    earn_badge(learner, name="Campus Badge")

    badges = _open_share(learner).json()["badges"]

    assert [badge["name"] for badge in badges] == ["Campus Badge"]


@pytest.mark.django_db
def test_visibility_is_read_when_the_link_is_opened(staff: User, learner: User) -> None:
    """A club that is unlisted after the link was made leaves it, and comes back when listed."""
    robotics = _club(staff, learner, "Robotics")
    raw_token, _ = create_record_share(learner, expires_in_days=30)
    path = f"/api/v1/record/{raw_token}/"

    assert _club_names(APIClient().get(path)) == ["Robotics"]
    Organization.objects.filter(pk=robotics.pk).update(visibility=UNLISTED)
    assert APIClient().get(path).json()["terms"] == []
    Organization.objects.filter(pk=robotics.pk).update(visibility=LISTED)
    assert _club_names(APIClient().get(path)) == ["Robotics"]


@pytest.mark.django_db
def test_the_students_own_record_keeps_everything(
    learner: User, quiet_circle: Organization
) -> None:
    """The student sees the unlisted club, its seats, event and badge on their own page."""
    client = APIClient()
    client.force_authenticate(user=learner)

    body = client.get(MY_RECORD_PATH).content.decode()

    assert [text for text in HIDDEN_TEXTS if text not in body] == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("choice", "stored"),
    [({}, False), ({"include_unlisted": False}, False), ({"include_unlisted": True}, True)],
    ids=["left-out", "off", "on"],
)
def test_the_choice_is_off_by_default_and_listed_for_the_student(
    learner: User, choice: dict[str, bool], stored: bool
) -> None:
    """The create call and the list both say what a link shows. Leaving the choice out means off."""
    client = APIClient()
    client.force_authenticate(user=learner)

    created = client.post(SHARES_PATH, {"expires_in_days": 30, **choice}, format="json")

    assert created.status_code == 201
    assert created.json()["include_unlisted"] is stored
    assert client.get(SHARES_PATH).json()[0]["include_unlisted"] is stored
    assert RecordShare.objects.get().include_unlisted is stored


@pytest.mark.django_db(transaction=True)
def test_links_from_before_the_upgrade_leave_unlisted_clubs_out() -> None:
    """The migration gives a link that already exists the default, which is off."""
    before = [("organizations", "0015_club_details")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    try:
        user = User.objects.create_user(email="vis-old@example.edu", display_name="Ada")
        old_share = executor.loader.project_state(before).apps.get_model(
            "organizations", "RecordShare"
        )
        old_share.objects.create(
            user_id=user.pk, token_hash="0" * 64, expires_at=datetime(2030, 1, 1, tzinfo=UTC)
        )
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())

    assert RecordShare.objects.get().include_unlisted is False
