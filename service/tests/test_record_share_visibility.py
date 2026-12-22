"""What a shared involvement record leaves out: unlisted clubs and members-only events."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from rest_framework.test import APIClient

from badge_support import earn_badge
from engage.accounts.models import User
from engage.badges.models import BadgeAward, BadgeClass
from engage.badges.services import evaluate_badges
from engage.events.models import Attendance, Event
from engage.events.services import (
    add_co_host,
    cancel_event,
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
EXPORT_PATH = "/api/v1/me/export/"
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
    # Checked in now, not when the event starts, so a badge given next comes after the check-in.
    check_in_registration(staff, register_for_event(event, learner), checked_in_at=timezone.now())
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


@pytest.fixture
def robotics(staff: User, learner: User) -> Organization:
    """Return a listed club with one campus event, one members-only event and a badge."""
    club = _club(staff, learner, "Robotics")
    _attend(staff, club, learner, "Build Night")
    _attend(staff, club, learner, "Committee Dinner", audience=Event.Audience.MEMBER)
    earn_badge(learner, name="Robotics Badge", issuer=club)
    return club


def _own_record(learner: User) -> Any:
    """Open the student's own record page.

    Args:
        learner: The student.

    Returns:
        The response.
    """
    client = APIClient()
    client.force_authenticate(user=learner)
    return client.get(MY_RECORD_PATH)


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
def test_a_link_that_includes_unlisted_clubs_matches_the_students_own_page(
    learner: User, quiet_circle: Organization, robotics: Organization
) -> None:
    """With the choice on, only the club addresses are missing from what the student sees."""
    own = _own_record(learner).json()
    for term in own["terms"]:
        for item in [*term["clubs"], *term["officer_roles"]]:
            del item["organization_slug"]
        for event in term["events"]:
            del event["club_slug"]

    shared = _open_share(learner, include_unlisted=True).json()

    assert (shared["terms"], shared["badges"]) == (own["terms"], own["badges"])


@pytest.mark.django_db
def test_a_default_link_looks_like_one_from_a_student_with_no_hidden_items(
    staff: User, learner: User, quiet_circle: Organization, robotics: Organization
) -> None:
    """The answer matches that of a student who only ever had the items shown."""
    twin = User.objects.create_user(email="vis-twin@example.edu", display_name="Ada Lovelace")
    create_membership_for_staff(staff, robotics, twin)
    event = Event.objects.get(title="Build Night")
    check_in_registration(staff, register_for_event(event, twin), checked_in_at=timezone.now())
    award = BadgeAward.objects.create(badge=BadgeClass.objects.get(issuer=robotics), user=twin)
    shown = BadgeAward.objects.get(badge=award.badge, user=learner)

    response, expected = _open_share(learner), _open_share(twin)

    assert _titles(response) == ["Build Night"]
    # Each award and each request has a random id of its own.
    body = response.content.decode().replace(str(shown.pk), str(award.pk))
    assert body == expected.content.decode()
    del response["X-Request-ID"], expected["X-Request-ID"]
    assert response.headers == expected.headers


@pytest.mark.django_db
def test_a_record_with_only_hidden_items_looks_like_an_empty_one(
    learner: User, quiet_circle: Organization
) -> None:
    """Every key and value matches an empty record, so nothing says that items were left out."""
    newcomer = User.objects.create_user(email="vis-new@example.edu", display_name="Ada Lovelace")
    term = Term.objects.create(
        name="Fall 2025", starts_on=date(2025, 8, 24), ends_on=date(2025, 12, 18)
    )
    OfficerTermRecord.objects.filter(user=learner).update(term=term)
    BadgeClass.objects.create(name="Club officer", rule_type=BadgeClass.RuleType.OFFICER_TERM)
    assert evaluate_badges() == 1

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


FALL = (date(2025, 8, 24), date(2025, 12, 18))
SPRING = (date(2026, 1, 11), date(2026, 5, 14))


def _noon(day: date) -> datetime:
    """Return noon UTC on a day.

    Args:
        day: The day.

    Returns:
        The instant.
    """
    return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)


def _do_what_counts(
    rule: str, staff: User, club: Organization, learner: User, dates: tuple[date, date]
) -> None:
    """Give the learner one item that a badge rule counts, in one club and one term.

    Args:
        rule: The badge rule to feed: a check-in, an officer seat or a membership.
        staff: Actor who creates the event.
        club: The club the item belongs to.
        learner: The student.
        dates: First and last day of the term. A check-in is dated on the first day.
    """
    term, _ = Term.objects.get_or_create(
        name=f"Term {dates[0]}", starts_on=dates[0], ends_on=dates[1]
    )
    if rule == BadgeClass.RuleType.ATTENDED_EVENTS:
        event = _attend(staff, club, learner, f"{club.name} event")
        Attendance.objects.filter(registration__event=event).update(checked_in_at=_noon(dates[0]))
    elif rule == BadgeClass.RuleType.OFFICER_TERM:
        OfficerTermRecord.objects.create(
            user=learner,
            organization=club,
            title="Lead",
            term=term,
            started_on=dates[0],
            ended_on=dates[1],
        )
    else:
        Membership.objects.filter(organization=club, user=learner).update(
            state=Membership.State.LEFT, decision_at=_noon(dates[0]), updated_at=_noon(dates[1])
        )


def _badge_names(response: Any) -> list[str]:
    """Return the badge names on a record response, in order.

    Args:
        response: The own or the public record response.

    Returns:
        The names.
    """
    return [badge["name"] for badge in response.json()["badges"]]


@pytest.mark.django_db
@pytest.mark.parametrize("rule", BadgeClass.RuleType.values)
@pytest.mark.parametrize(
    ("clubs", "kept"),
    [
        ([UNLISTED], False),
        ([LISTED], True),
        ([UNLISTED, LISTED], False),
        ([LISTED, UNLISTED], False),
        ([LISTED, LISTED], True),
    ],
    ids=["hidden", "shown", "hidden-shown", "shown-hidden", "both-shown"],
)
def test_a_badge_stays_only_when_shown_items_earn_it(
    staff: User, learner: User, rule: str, clubs: list[str], kept: bool
) -> None:
    """A campus-wide badge that needs a hidden item, even one of two, is left off a default link."""
    for number, (visibility, dates) in enumerate(zip(clubs, (FALL, SPRING), strict=False)):
        club = _club(staff, learner, f"Club {number}", visibility=visibility)
        _do_what_counts(rule, staff, club, learner, dates)
    BadgeClass.objects.create(name="Campus Badge", rule_type=rule, rule_count=len(clubs))
    assert evaluate_badges() == 1

    assert _badge_names(_open_share(learner)) == (["Campus Badge"] if kept else [])
    assert _badge_names(_open_share(learner, include_unlisted=True)) == ["Campus Badge"]


@pytest.mark.django_db
@pytest.mark.parametrize("rule", BadgeClass.RuleType.values)
def test_a_badge_older_than_the_items_shown_is_left_out(
    staff: User, learner: User, rule: str
) -> None:
    """A badge given in fall for a hidden club stays out, though a listed club came in spring."""
    quiet = _club(staff, learner, "Quiet Circle", visibility=UNLISTED)
    _do_what_counts(rule, staff, quiet, learner, FALL)
    badge = BadgeClass.objects.create(name="Campus Badge", rule_type=rule)
    evaluate_badges()
    BadgeAward.objects.filter(badge=badge).update(awarded_at=_noon(FALL[1]))
    _do_what_counts(rule, staff, _club(staff, learner, "Robotics"), learner, SPRING)

    assert _badge_names(_open_share(learner)) == []

    BadgeAward.objects.filter(badge=badge).update(awarded_at=_noon(SPRING[1]))
    assert _badge_names(_open_share(learner)) == ["Campus Badge"]


@pytest.mark.django_db
def test_a_badge_older_than_the_club_joined_as_an_officer_is_left_out(
    staff: User, learner: User
) -> None:
    """A current seat counts once the student had joined its club, which is the day shown."""
    fall = Term.objects.create(name="Fall 2025", starts_on=FALL[0], ends_on=FALL[1])
    robotics = _club(staff, learner, "Robotics")
    seat = Membership.objects.filter(organization=robotics, user=learner)
    seat.update(role=Membership.Role.OFFICER, term=fall, decision_at=_noon(date(2025, 11, 1)))
    BadgeClass.objects.create(name="Campus Badge", rule_type=BadgeClass.RuleType.OFFICER_TERM)
    assert evaluate_badges() == 1

    BadgeAward.objects.update(awarded_at=_noon(date(2025, 9, 2)))
    assert _badge_names(_open_share(learner)) == []
    BadgeAward.objects.update(awarded_at=_noon(date(2025, 11, 1)))
    assert _badge_names(_open_share(learner)) == ["Campus Badge"]


@pytest.mark.django_db
def test_an_officer_badge_needs_a_shown_seat_that_reached_its_term(
    staff: User, learner: User
) -> None:
    """Neither the hidden club's seat nor a shown seat that ended before its term keeps a badge."""
    quiet = _club(staff, learner, "Quiet Circle", visibility=UNLISTED)
    _do_what_counts(BadgeClass.RuleType.OFFICER_TERM, staff, quiet, learner, FALL)
    robotics = _club(staff, learner, "Robotics")
    early = OfficerTermRecord.objects.create(
        user=learner,
        organization=robotics,
        title="Lead",
        term=Term.objects.create(name="Spring 2026", starts_on=SPRING[0], ends_on=SPRING[1]),
        started_on=SPRING[0] - timedelta(days=5),
        ended_on=SPRING[0] - timedelta(days=1),
    )
    BadgeClass.objects.create(name="Campus Badge", rule_type=BadgeClass.RuleType.OFFICER_TERM)
    assert evaluate_badges() == 1

    assert _badge_names(_open_share(learner)) == []
    assert _badge_names(_open_share(learner, include_unlisted=True)) == ["Campus Badge"]
    OfficerTermRecord.objects.filter(pk=early.pk).update(ended_on=SPRING[1])
    assert _badge_names(_open_share(learner)) == ["Campus Badge"]


@pytest.mark.django_db
def test_a_seat_for_a_coming_term_does_not_keep_an_older_badge(staff: User, learner: User) -> None:
    """A badge given after a seat began, but before that seat's term did, was not earned by it."""
    quiet = _club(staff, learner, "Quiet Circle", visibility=UNLISTED)
    _do_what_counts(BadgeClass.RuleType.OFFICER_TERM, staff, quiet, learner, FALL)
    robotics = _club(staff, learner, "Robotics")
    _do_what_counts(BadgeClass.RuleType.OFFICER_TERM, staff, robotics, learner, SPRING)
    appointed_on = SPRING[0] - timedelta(days=5)
    OfficerTermRecord.objects.filter(organization=robotics).update(started_on=appointed_on)
    BadgeClass.objects.create(name="Campus Badge", rule_type=BadgeClass.RuleType.OFFICER_TERM)
    assert evaluate_badges() == 1

    BadgeAward.objects.update(awarded_at=_noon(appointed_on))
    assert _badge_names(_open_share(learner)) == []
    BadgeAward.objects.update(awarded_at=_noon(SPRING[0]))
    assert _badge_names(_open_share(learner)) == ["Campus Badge"]


@pytest.mark.django_db
def test_a_listed_clubs_badge_does_not_count_events_the_link_leaves_out(
    staff: User, learner: User
) -> None:
    """A badge for two check-ins stays out when one was members-only, or was later cancelled."""
    robotics = _club(staff, learner, "Robotics")
    _attend(staff, robotics, learner, "Build Night")
    _attend(staff, robotics, learner, "Committee Dinner", audience=Event.Audience.MEMBER)
    BadgeClass.objects.create(
        name="Regular",
        issuer=robotics,
        rule_type=BadgeClass.RuleType.ATTENDED_EVENTS,
        rule_count=2,
    )
    assert evaluate_badges() == 1

    assert _badge_names(_open_share(learner)) == []
    fair = _attend(staff, robotics, learner, "Robot Fair")
    BadgeAward.objects.update(awarded_at=timezone.now())
    assert _badge_names(_open_share(learner)) == ["Regular"]
    cancel_event(staff, fair)
    assert _badge_names(_open_share(learner)) == []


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
def test_the_students_own_page_and_export_keep_everything(
    learner: User, quiet_circle: Organization, robotics: Organization
) -> None:
    """A default link takes nothing from the student's own page or from their data export."""
    _open_share(learner)
    client = APIClient()
    client.force_authenticate(user=learner)

    for path in (MY_RECORD_PATH, EXPORT_PATH):
        response = client.get(path)
        assert response.status_code == 200
        body = response.content.decode()
        assert [text for text in (*HIDDEN_TEXTS, "Committee Dinner") if text not in body] == []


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
def test_links_from_before_the_upgrade_leave_unlisted_clubs_out(
    learner: User, quiet_circle: Organization, robotics: Organization
) -> None:
    """Links stored by v0.3.1 go through the migration. A live one hides, and an ended one is 404.

    The rows are written without the new column, as v0.3.1 writes them.
    """
    now = timezone.now()
    next_month = now + timedelta(days=30)
    links: dict[str, dict[str, datetime]] = {
        "live-token": {"expires_at": next_month},
        "expired-token": {"expires_at": now - timedelta(minutes=1)},
        "revoked-token": {"expires_at": next_month, "revoked_at": now},
    }
    before = [("organizations", "0015_club_details")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    try:
        old_share = executor.loader.project_state(before).apps.get_model(
            "organizations", "RecordShare"
        )
        for token, dates in links.items():
            digest = hashlib.sha256(token.encode()).hexdigest()
            old_share.objects.create(user_id=learner.pk, token_hash=digest, **dates)
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())

    live, expired, revoked = (APIClient().get(f"/api/v1/record/{token}/") for token in links)

    assert live.status_code == 200
    body = live.content.decode()
    assert [text for text in (*HIDDEN_TEXTS, "Committee Dinner") if text in body] == []
    assert _club_names(live) == ["Robotics"]
    assert _titles(live) == ["Build Night"]
    assert _badge_names(live) == ["Robotics Badge"]
    assert (expired.status_code, revoked.status_code) == (404, 404)
    assert expired.content == revoked.content
