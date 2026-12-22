"""Discovery for students: events list filters, text search, and the clubs directory search."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event
from engage.events.services import (
    create_event,
    mark_event_interest,
    publish_event,
    register_for_event,
)
from engage.organizations.models import Organization
from engage.organizations.services import create_organization, follow_organization
from test_api import auth_header_for_user


@pytest.fixture
def api() -> APIClient:
    """Unauthenticated DRF test client."""
    return APIClient()


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff user who creates clubs and events."""
    return User.objects.create_user(email="c8-disc-staff@example.edu", is_staff=True)


@pytest.fixture
def learner(db: None) -> User:
    """A signed-in student."""
    return User.objects.create_user(email="c8-disc-learner@example.edu")


@pytest.fixture
def robotics(staff: User) -> Organization:
    """A listed club whose description mentions rovers."""
    return create_organization(
        staff,
        slug="c8-robotics",
        name="C8 Robotics Society",
        description="Build rovers and drones.",
    )


@pytest.fixture
def culinary(staff: User) -> Organization:
    """A listed club whose description mentions fermentation."""
    return create_organization(
        staff,
        slug="c8-culinary",
        name="C8 Culinary Guild",
        description="Fermentation and cooking.",
    )


def _at(hours: int) -> datetime:
    """Return an instant at noon UTC, a number of days from today, so the dates are stable."""
    noon = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)
    return noon + timedelta(days=5, hours=hours)


def _published(
    staff: User,
    club: Organization,
    title: str,
    *,
    starts: datetime,
    description: str = "",
    category: str = Event.Category.WORKSHOP,
    audience: str | None = None,
    location: str = "",
) -> Event:
    """Create and publish one event that starts at a given instant."""
    draft = create_event(
        staff,
        club,
        title=title,
        starts_at=starts,
        ends_at=starts + timedelta(hours=1),
        description=description,
        category=category,
        audience=audience,
        location=location,
    )
    return publish_event(staff, draft)


@pytest.fixture
def events(staff: User, robotics: Organization, culinary: Organization) -> dict[str, Event]:
    """Four events across two clubs. The fourth is members only, so a non-member never sees it."""
    return {
        "rover": _published(
            staff,
            robotics,
            "Rover workshop",
            starts=_at(0),
            description="Hands on with rovers.",
        ),
        "ai": _published(
            staff,
            robotics,
            "AI talk",
            starts=_at(24),
            description="Deep learning for rovers.",
            category=Event.Category.SPEAKER,
        ),
        "dumpling": _published(
            staff,
            culinary,
            "Dumpling night",
            starts=_at(48),
            description="Fermentation tasting.",
            category=Event.Category.SOCIAL,
        ),
        "dinner": _published(
            staff,
            culinary,
            "Members dinner",
            starts=_at(72),
            audience=Event.Audience.MEMBER,
        ),
    }


def _list(api: APIClient, user: User, **params: Any) -> list[str]:
    """Return the titles of the events list for a student, in response order."""
    response = api.get("/api/v1/events/", params, **auth_header_for_user(user))
    assert response.status_code == 200, response.content
    return [row["title"] for row in response.json()["results"]]


def _day(hours: int) -> str:
    """Return the ISO date of the day that a catalogue instant falls on."""
    return _at(hours).date().isoformat()


@pytest.mark.django_db
def test_category_filter_is_applied_by_the_existing_parameter(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    assert _list(api, learner, category="speaker") == ["AI talk"]


@pytest.mark.django_db
def test_date_range_is_half_open_and_day_bounds_are_midnight(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    # From the day of the first event (midnight) up to the day two later (midnight, excluded).
    picked = _list(api, learner, **{"from": _day(0), "to": _day(48)})

    assert picked == ["Rover workshop", "AI talk"]


@pytest.mark.django_db
def test_date_and_time_bounds_with_an_offset_are_exact_instants(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    # 13:00 at +01:00 is 12:00 UTC, the start of the first event, which is included.
    picked = _list(api, learner, **{"from": f"{_day(0)}T13:00:00+01:00"})

    assert picked == ["Rover workshop", "AI talk", "Dumpling night"]


@pytest.mark.django_db
def test_a_bound_without_an_offset_is_read_in_the_campus_time_zone(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    campus_zone = ZoneInfo(settings.TIME_ZONE)
    local_start = _at(0).astimezone(campus_zone).replace(tzinfo=None, second=0, microsecond=0)

    picked = _list(api, learner, **{"from": local_start.isoformat()})

    assert "Rover workshop" in picked


@pytest.mark.django_db
def test_a_date_bound_is_midnight_in_the_campus_time_zone(
    api: APIClient, learner: User, staff: User, robotics: Organization, settings: Any
) -> None:
    """19:00 on 1 December in Los Angeles is already 2 December in UTC."""
    settings.TIME_ZONE = "America/Los_Angeles"
    _published(staff, robotics, "Evening demo", starts=datetime(2030, 12, 2, 3, tzinfo=UTC))

    assert _list(api, learner, **{"from": "2030-12-01", "to": "2030-12-02"}) == ["Evening demo"]
    assert _list(api, learner, **{"from": "2030-12-02", "to": "2030-12-03"}) == []


@pytest.mark.django_db
def test_unreadable_dates_are_a_bad_request(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    response = api.get("/api/v1/events/", {"from": "next tuesday"}, **auth_header_for_user(learner))

    assert response.status_code == 400
    assert "from" in response.json()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "value"),
    [
        # Valid ISO strings, but the instant falls outside the range a database can hold in UTC.
        ("from", "0001-01-01T00:00:00+05:00"),
        ("to", "9999-12-31T23:59:59-05:00"),
    ],
)
def test_dates_outside_the_storable_range_are_a_bad_request(
    api: APIClient, learner: User, events: dict[str, Event], name: str, value: str
) -> None:
    response = api.get("/api/v1/events/", {name: value}, **auth_header_for_user(learner))

    assert response.status_code == 400
    assert name in response.json()


@pytest.mark.django_db
def test_a_range_that_starts_during_an_event_still_lists_it(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    # The rover workshop runs from 12:00 to 13:00 UTC, so a range that opens at 12:30 still has it.
    during = (_at(0) + timedelta(minutes=30)).isoformat()
    after_it_ends = (_at(0) + timedelta(hours=2)).isoformat()

    assert "Rover workshop" in _list(api, learner, **{"from": during})
    assert "Rover workshop" not in _list(api, learner, **{"from": after_it_ends})


@pytest.mark.django_db
def test_following_shows_only_the_clubs_the_student_follows(
    api: APIClient, learner: User, robotics: Organization, events: dict[str, Event]
) -> None:
    assert _list(api, learner, following="1") == []

    follow_organization(learner, robotics)

    assert _list(api, learner, following="1") == ["Rover workshop", "AI talk"]


@pytest.mark.django_db
def test_interested_shows_only_events_the_student_marked(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    mark_event_interest(learner, events["dumpling"])

    assert _list(api, learner, interested="1") == ["Dumpling night"]
    assert _list(api, learner, interested="0") == ["Rover workshop", "AI talk", "Dumpling night"]


@pytest.mark.django_db
def test_filters_combine(
    api: APIClient,
    learner: User,
    robotics: Organization,
    events: dict[str, Event],
) -> None:
    follow_organization(learner, robotics)
    mark_event_interest(learner, events["ai"])
    mark_event_interest(learner, events["dumpling"])

    picked = _list(api, learner, following="1", interested="1", category="speaker")

    assert picked == ["AI talk"]


@pytest.mark.django_db
def test_text_search_matches_title_and_description_without_case_or_stemming(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    # "rovers" is in two descriptions and "Rover" in one title, so the title match is included.
    assert set(_list(api, learner, q="rovers")) == {"Rover workshop", "AI talk"}
    assert _list(api, learner, q="DUMPLING") == ["Dumpling night"]
    assert _list(api, learner, q="ferment") == ["Dumpling night"]


@pytest.mark.django_db
def test_blank_search_changes_nothing(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    assert _list(api, learner, q="   ") == ["Rover workshop", "AI talk", "Dumpling night"]


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/v1/events/", "/api/v1/organizations/"])
def test_a_nul_character_in_the_search_text_is_a_bad_request(
    api: APIClient, learner: User, events: dict[str, Event], path: str
) -> None:
    # PostgreSQL refuses a NUL character in a query string, so it must never reach the database.
    response = api.get(path, {"q": "rover\x00"}, **auth_header_for_user(learner))

    assert response.status_code == 400
    assert "q" in response.json()


@pytest.mark.django_db
def test_event_search_matches_the_location(
    api: APIClient, staff: User, learner: User, robotics: Organization
) -> None:
    _published(staff, robotics, "Open lab", starts=_at(0), location="Engineering annex, room 4")

    assert _list(api, learner, q="annex") == ["Open lab"]


@pytest.mark.django_db
def test_search_with_no_match_is_empty(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    assert _list(api, learner, q="zzz no such event") == []


@pytest.mark.django_db
def test_list_filters_do_not_change_a_single_event_read(
    api: APIClient, learner: User, events: dict[str, Event]
) -> None:
    response = api.get(
        f"/api/v1/events/{events['dumpling'].pk}/",
        {"q": "zzz", "interested": "1", "from": "bad", "following": "1"},
        **auth_header_for_user(learner),
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Dumpling night"


@pytest.mark.django_db
def test_club_directory_search_matches_name_and_description(
    api: APIClient, learner: User, robotics: Organization, culinary: Organization
) -> None:
    headers = auth_header_for_user(learner)

    by_name = api.get("/api/v1/organizations/", {"q": "culinary"}, **headers).json()["results"]
    by_body = api.get("/api/v1/organizations/", {"q": "drones"}, **headers).json()["results"]
    no_match = api.get("/api/v1/organizations/", {"q": "zzz"}, **headers).json()["results"]

    assert [row["name"] for row in by_name] == ["C8 Culinary Guild"]
    assert [row["name"] for row in by_body] == ["C8 Robotics Society"]
    assert no_match == []


@pytest.mark.django_db
def test_club_directory_search_matches_the_tagline_and_slug(
    api: APIClient, learner: User, staff: User
) -> None:
    create_organization(
        staff,
        slug="c8-chess-club",
        name="Board Games",
        description="Weekly play.",
        tagline="Grandmaster openings",
    )
    headers = auth_header_for_user(learner)

    by_tagline = api.get("/api/v1/organizations/", {"q": "grandmaster"}, **headers).json()
    by_slug = api.get("/api/v1/organizations/", {"q": "c8-chess"}, **headers).json()

    assert [row["name"] for row in by_tagline["results"]] == ["Board Games"]
    assert [row["name"] for row in by_slug["results"]] == ["Board Games"]


@pytest.mark.django_db
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="requires PostgreSQL full-text search"
)
def test_postgres_club_search_matches_a_tagline_word_by_stem(
    api: APIClient, learner: User, staff: User
) -> None:
    # "marathons" is not a substring of the tagline, so only the stemmed tagline vector can match.
    create_organization(
        staff,
        slug="c8-harriers",
        name="Harriers",
        description="Weekly outings.",
        tagline="Marathon training",
    )

    names = [
        row["name"]
        for row in api.get(
            "/api/v1/organizations/", {"q": "marathons"}, **auth_header_for_user(learner)
        ).json()["results"]
    ]

    assert names == ["Harriers"]


@pytest.mark.django_db
def test_club_directory_keeps_the_existing_search_parameter(
    api: APIClient, learner: User, robotics: Organization, culinary: Organization
) -> None:
    response = api.get(
        "/api/v1/organizations/", {"search": "culinary"}, **auth_header_for_user(learner)
    )

    assert [row["name"] for row in response.json()["results"]] == ["C8 Culinary Guild"]


@pytest.mark.django_db
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="requires PostgreSQL full-text search"
)
def test_postgres_ranks_a_title_match_above_a_description_match(
    api: APIClient, staff: User, learner: User, robotics: Organization
) -> None:
    # The description match starts first, so only the rank can put the title match on top.
    _published(
        staff,
        robotics,
        "Engineering talk",
        starts=_at(0),
        description="Rover systems in depth.",
    )
    _published(staff, robotics, "Rover basics", starts=_at(96))

    assert _list(api, learner, q="rover") == ["Rover basics", "Engineering talk"]
    # An explicit ordering overrides relevance.
    assert _list(api, learner, q="rover", ordering="starts_at") == [
        "Engineering talk",
        "Rover basics",
    ]


@pytest.mark.django_db
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="requires PostgreSQL full-text search"
)
def test_postgres_ranks_club_names_above_descriptions(
    api: APIClient, learner: User, staff: User
) -> None:
    create_organization(staff, slug="c8-rank-body", name="Hiking Club", description="Rover trails.")
    create_organization(staff, slug="c8-rank-name", name="Rover Club", description="Walks.")

    names = [
        row["name"]
        for row in api.get(
            "/api/v1/organizations/", {"q": "rover"}, **auth_header_for_user(learner)
        ).json()["results"]
    ]

    assert names == ["Rover Club", "Hiking Club"]


@pytest.mark.django_db
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="requires PostgreSQL full-text search"
)
def test_my_rsvps_search_is_distinct_and_ranked_on_postgres(
    api: APIClient, staff: User, learner: User, robotics: Organization
) -> None:
    # The My RSVPs tab de-duplicates rows, so the search rank must survive a DISTINCT query.
    title_match = _published(staff, robotics, "Rover basics", starts=_at(96))
    body_match = _published(
        staff, robotics, "Engineering talk", starts=_at(0), description="Rover systems."
    )
    register_for_event(title_match, learner)
    register_for_event(body_match, learner)

    assert _list(api, learner, tab="mine", q="rover") == ["Rover basics", "Engineering talk"]
