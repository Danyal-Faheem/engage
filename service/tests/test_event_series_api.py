"""API tests for repeating events: create, read, scoped changes, publish, cancel, permissions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event, EventSeries
from engage.events.services import create_event_series, publish_event_series
from engage.organizations.models import Membership, Organization

NEW_YORK = ZoneInfo("America/New_York")
NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
FIRST = datetime(2027, 1, 5, 18, 0, tzinfo=NEW_YORK)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the service clock to a Monday so the first Tuesday date is upcoming."""
    monkeypatch.setattr(timezone, "now", lambda: NOW)


@pytest.fixture
def staff(db: Any) -> User:
    return User.objects.create_user(email="series-api-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    return Organization.objects.create(slug="series-api", name="Series API", created_by=staff)


@pytest.fixture
def officer(club: Organization) -> User:
    user = User.objects.create_user(email="series-api-officer@example.edu")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def learner(db: Any) -> User:
    return User.objects.create_user(email="series-api-learner@example.edu")


def _client(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _series(staff: User, club: Organization) -> EventSeries:
    return create_event_series(
        staff,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        starts_at=FIRST,
        ends_at=FIRST + timedelta(hours=1),
        title="Robotics",
        event_timezone="America/New_York",
    )


def _body(club: Organization, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "organization": str(club.pk),
        "rrule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        "title": "Robotics",
        "category": "workshop",
        "audience": "campus",
        "starts_at": FIRST.isoformat(),
        "ends_at": (FIRST + timedelta(hours=1)).isoformat(),
        "timezone": "America/New_York",
        "location": "Lab 2",
    }
    body.update(extra)
    return body


@pytest.mark.django_db
def test_officer_creates_a_series_and_gets_its_summary(
    officer: User, club: Organization, clock: None
) -> None:
    response = _client(officer).post("/api/v1/event-series/", _body(club), format="json")

    assert response.status_code == 201, response.json()
    data = response.json()
    assert data["summary"] == "Every Tuesday, 6–7 pm"
    assert data["rrule"] == "FREQ=WEEKLY;INTERVAL=1;BYDAY=TU;COUNT=4"
    assert data["is_published"] is False
    assert data["duration_minutes"] == 60
    dates = _client(officer).get(f"/api/v1/events/?organization={club.pk}").json()
    rows = dates["results"] if isinstance(dates, dict) else dates
    assert len(rows) == 4
    assert rows[0]["series"] == {
        "id": data["id"],
        "summary": "Every Tuesday, 6–7 pm",
        "published": False,
    }


@pytest.mark.django_db
def test_non_officers_cannot_create_read_change_publish_or_cancel_a_series(
    staff: User, club: Organization, learner: User, clock: None
) -> None:
    series = _series(staff, club)
    client = _client(learner)

    assert client.post("/api/v1/event-series/", _body(club), format="json").status_code == 403
    assert client.get(f"/api/v1/event-series/{series.pk}/").status_code == 404
    assert (
        client.patch(
            f"/api/v1/event-series/{series.pk}/?scope=all",
            {"title": "Mine"},
            format="json",
        ).status_code
        == 404
    )
    assert client.post(f"/api/v1/event-series/{series.pk}/publish/").status_code == 404
    assert client.post(f"/api/v1/event-series/{series.pk}/cancel/?scope=all").status_code == 404
    series.refresh_from_db()
    assert series.title == "Robotics"
    assert series.published_at is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("get", "", None),
        ("head", "", None),
        ("options", "", None),
        ("patch", "?scope=all", {"title": "Mine"}),
        ("patch", "?scope=all", {"title": "x" * 300}),
        ("patch", "?scope=sometimes", {}),
        ("put", "", {"title": "Mine"}),
        ("delete", "", None),
        ("post", "publish/", None),
        ("post", "cancel/?scope=all", None),
        ("post", "cancel/?scope=sometimes", None),
        ("options", "publish/", None),
        ("options", "cancel/", None),
    ],
)
def test_a_series_of_another_club_answers_exactly_like_a_missing_one(
    staff: User,
    club: Organization,
    learner: User,
    clock: None,
    method: str,
    suffix: str,
    body: dict[str, Any] | None,
) -> None:
    """The caller is an officer elsewhere, and only a member of the club that runs the series."""
    series = _series(staff, club)
    own_club = Organization.objects.create(slug="chess", name="Chess", created_by=staff)
    for joined, role in ((club, Membership.Role.MEMBER), (own_club, Membership.Role.OFFICER)):
        Membership.objects.create(
            organization=joined, user=learner, state=Membership.State.ACTIVE, role=role
        )
    client = _client(learner)

    def answer(series_id: object) -> tuple[int, bytes]:
        url = f"/api/v1/event-series/{series_id}/{suffix}"
        response = client.generic(
            method.upper(),
            url,
            b"" if body is None else json.dumps(body),
            content_type="application/json",
        )
        return response.status_code, response.content

    hidden = answer(series.pk)

    assert hidden == answer(uuid4())
    # OPTIONS, PUT and DELETE answer before any lookup.
    assert hidden[0] == {"options": 200, "put": 405, "delete": 405}.get(method, 404)


@pytest.mark.django_db
def test_anonymous_callers_are_refused(club: Organization, clock: None) -> None:
    response = APIClient().post("/api/v1/event-series/", _body(club), format="json")

    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_bad_rules_and_times_are_field_errors(
    officer: User, club: Organization, clock: None
) -> None:
    client = _client(officer)

    bad_rule = client.post(
        "/api/v1/event-series/",
        _body(club, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3;DTSTART=20270101T000000"),
        format="json",
    )
    assert bad_rule.status_code == 400
    assert "rrule" in bad_rule.json()

    backwards = client.post(
        "/api/v1/event-series/",
        _body(club, ends_at=(FIRST - timedelta(hours=1)).isoformat()),
        format="json",
    )
    assert backwards.status_code == 400
    assert "ends_at" in backwards.json()


@pytest.mark.django_db
def test_a_date_says_whether_its_series_is_already_live(
    staff: User, club: Organization, officer: User, clock: None
) -> None:
    """A date says if its series is live, so a date withdrawn from review publishes on its own."""
    series = _series(staff, club)
    date = Event.objects.filter(series=series).order_by("starts_at").first()
    assert date is not None

    before = _client(officer).get(f"/api/v1/events/{date.pk}/").json()["series"]
    assert before["published"] is False

    publish_event_series(staff, series)
    after = _client(officer).get(f"/api/v1/events/{date.pk}/").json()["series"]
    assert after["published"] is True


def test_detail_is_for_managers_and_events_carry_a_summary_only_when_in_a_series(
    staff: User, club: Organization, officer: User, learner: User, clock: None
) -> None:
    series = _series(staff, club)
    publish_event_series(staff, series)
    date = Event.objects.filter(series=series).order_by("starts_at").first()
    assert date is not None

    detail = _client(officer).get(f"/api/v1/event-series/{series.pk}/")
    assert detail.status_code == 200
    assert detail.json()["summary"] == "Every Tuesday, 6–7 pm"

    event = _client(learner).get(f"/api/v1/events/{date.pk}/")
    assert event.status_code == 200
    assert event.json()["series"] == {
        "id": str(series.pk),
        "summary": "Every Tuesday, 6–7 pm",
        "published": True,
    }

    standalone = Event.objects.create(
        organization=club,
        creator=staff,
        title="One-off",
        starts_at=FIRST + timedelta(days=60),
        ends_at=FIRST + timedelta(days=60, hours=1),
        status=Event.Status.PUBLISHED,
    )
    plain = _client(learner).get(f"/api/v1/events/{standalone.pk}/").json()
    assert plain["series"] is None


@pytest.mark.django_db
def test_this_scope_changes_one_date_and_refuses_unrelated_fields(
    staff: User, club: Organization, officer: User, clock: None
) -> None:
    series = _series(staff, club)
    second = Event.objects.filter(series=series).order_by("starts_at")[1]
    client = _client(officer)
    url = f"/api/v1/event-series/{series.pk}/?scope=this&occurrence={second.pk}"

    changed = client.patch(url, {"title": "Guest talk"}, format="json")
    refused = client.patch(url, {"rrule": "FREQ=DAILY;COUNT=2"}, format="json")

    assert changed.status_code == 200, changed.json()
    assert changed.json()["title"] == "Guest talk"
    assert Event.objects.get(pk=second.pk).series_detached is True
    assert refused.status_code == 400
    assert "rrule" in refused.json()


@pytest.mark.django_db
def test_all_scope_takes_shared_details_only(
    staff: User, club: Organization, officer: User, clock: None
) -> None:
    series = _series(staff, club)
    client = _client(officer)

    refused = client.patch(
        f"/api/v1/event-series/{series.pk}/?scope=all",
        {"starts_at": FIRST.isoformat()},
        format="json",
    )
    changed = client.patch(
        f"/api/v1/event-series/{series.pk}/?scope=all", {"location": "Lab 9"}, format="json"
    )

    assert refused.status_code == 400
    assert "starts_at" in refused.json()
    assert changed.status_code == 200
    assert changed.json()["location"] == "Lab 9"
    assert set(Event.objects.filter(series=series).values_list("location", flat=True)) == {"Lab 9"}


@pytest.mark.django_db
def test_following_scope_returns_the_new_series(
    staff: User, club: Organization, officer: User, clock: None
) -> None:
    series = _series(staff, club)
    second = Event.objects.filter(series=series).order_by("starts_at")[1]

    response = _client(officer).patch(
        f"/api/v1/event-series/{series.pk}/?scope=following&occurrence={second.pk}",
        {"rrule": "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;COUNT=2"},
        format="json",
    )

    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["id"] != str(series.pk)
    assert data["summary"] == "Every 2 weeks on Tuesday, 6–7 pm"
    assert Event.objects.filter(series_id=data["id"]).count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("", 400),
        ("?scope=sometimes", 400),
        ("?scope=this", 400),
        ("?scope=this&occurrence=not-a-uuid", 400),
        ("?scope=all&occurrence=00000000-0000-0000-0000-000000000000", 400),
    ],
)
def test_scope_and_date_parameters_are_checked(
    staff: User, club: Organization, officer: User, clock: None, query: str, status: int
) -> None:
    series = _series(staff, club)

    response = _client(officer).patch(
        f"/api/v1/event-series/{series.pk}/{query}", {"title": "X"}, format="json"
    )

    assert response.status_code == status


@pytest.mark.django_db
def test_a_date_from_another_series_is_refused(
    staff: User, club: Organization, officer: User, clock: None
) -> None:
    series = _series(staff, club)
    other = create_event_series(
        staff,
        club,
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=2",
        starts_at=FIRST + timedelta(days=60),
        ends_at=FIRST + timedelta(days=60, hours=1),
        title="Other",
        event_timezone="America/New_York",
    )
    stranger = Event.objects.filter(series=other).first()
    assert stranger is not None

    response = _client(officer).patch(
        f"/api/v1/event-series/{series.pk}/?scope=this&occurrence={stranger.pk}",
        {"title": "Nope"},
        format="json",
    )

    assert response.status_code == 400
    assert "occurrence" in response.json()


@pytest.mark.django_db
def test_publish_and_cancel_actions_follow_their_scopes(
    staff: User, club: Organization, officer: User, learner: User, clock: None
) -> None:
    series = _series(staff, club)
    client = _client(officer)

    published = client.post(f"/api/v1/event-series/{series.pk}/publish/")
    assert published.status_code == 200
    assert published.json()["is_published"] is True
    listed = _client(learner).get(f"/api/v1/events/?organization={club.pk}").json()
    rows = listed["results"] if isinstance(listed, dict) else listed
    assert len(rows) == 4

    missing_scope = client.post(f"/api/v1/event-series/{series.pk}/cancel/")
    assert missing_scope.status_code == 400
    cancelled = client.post(f"/api/v1/event-series/{series.pk}/cancel/?scope=all")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    series.refresh_from_db()
    assert series.status == EventSeries.Status.CANCELLED
