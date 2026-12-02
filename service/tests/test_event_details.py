"""Event details: the online join link, accessibility notes and free food.

The join link reaches only registered people and the event's managers. It never reaches the
calendar, webhooks, notifications or the public API. Changing it on a published event notifies
registrants, the way a time or place change does, and never changes the calendar.
"""

from __future__ import annotations

import io
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events import services as event_services
from engage.events.calendar import events_calendar
from engage.events.models import Event, EventSeries, Registration
from engage.events.services import (
    add_co_host,
    cancel_registration,
    claim_offer,
    create_event,
    create_event_series,
    publish_event,
    register_for_event,
    split_event_series,
    update_event,
    update_event_series_occurrence,
    update_event_series_template,
)
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.jobs.services import run_pending_jobs
from engage.media.models import MediaAsset
from engage.media.services import upload_media
from engage.notifications.models import Notification, NotificationKind, OutboundEmail
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization

pytestmark = pytest.mark.django_db

LINK = "https://meet.example.org/space-robotics"


def _next_tuesday_evening() -> Any:
    """Return the first Tuesday at 18:00 UTC at least ten days away."""
    day = timezone.now() + timedelta(days=10)
    days_ahead = (1 - day.weekday()) % 7
    return (day + timedelta(days=days_ahead)).replace(hour=18, minute=0, second=0, microsecond=0)


START = _next_tuesday_evening()
END = START + timedelta(hours=2)
WEEKLY = "FREQ=WEEKLY;BYDAY=TU;COUNT=4"


@pytest.fixture
def staff(db: None) -> User:
    """Campus staff, who may publish and manage any club's events."""
    return User.objects.create_user(email="details-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    """An active club whose events the tests create."""
    return create_organization(staff, slug="details-club", name="Details Club")


@pytest.fixture
def learner(db: None) -> User:
    """A student who may register for events."""
    return User.objects.create_user(email="details-learner@example.edu")


def _published(staff: User, club: Organization, *, title: str = "Mixer", **extra: Any) -> Event:
    """Create and publish an event three days from now."""
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        staff, club, title=title, starts_at=start, ends_at=start + timedelta(hours=1), **extra
    )
    published = publish_event(staff, event)
    run_pending_jobs()
    return published


def _inbox(user: User, kind: str) -> list[Notification]:
    """Return the user's inbox rows of one kind."""
    return list(Notification.objects.filter(user=user, kind=kind))


def test_create_event_keeps_a_trimmed_https_link_and_the_other_details(
    staff: User, club: Organization
) -> None:
    event = create_event(
        staff,
        club,
        title="Space talk",
        starts_at=START,
        ends_at=END,
        online_url=f"  {LINK}  ",
        accessibility_notes="Step-free entrance from the east doors.",
        free_food=True,
    )
    event.refresh_from_db()
    assert event.online_url == LINK
    assert event.accessibility_notes == "Step-free entrance from the east doors."
    assert event.free_food is True


@pytest.mark.parametrize(
    "bad_link",
    [
        "http://meet.example.org/space-robotics",
        "javascript:alert(1)",
        "meet.example.org/space-robotics",
        "https://",
    ],
)
def test_a_link_that_is_not_https_is_refused_on_the_online_url_field(
    staff: User, club: Organization, bad_link: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        create_event(staff, club, title="Talk", starts_at=START, ends_at=END, online_url=bad_link)
    assert refused.value.message_dict == {"online_url": ["Use a link that starts with https://."]}
    assert not Event.objects.filter(title="Talk").exists()


def test_a_refused_link_changes_nothing_on_a_published_event(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, online_url=LINK)
    with pytest.raises(ValidationError):
        update_event(staff, event, online_url="http://insecure.example.org/")
    event.refresh_from_db()
    assert event.online_url == LINK


def test_a_blank_link_removes_the_link(staff: User, club: Organization) -> None:
    event = _published(staff, club, online_url=LINK)
    update_event(staff, event, online_url="   ")
    event.refresh_from_db()
    assert event.online_url == ""


def test_a_new_link_on_a_published_event_notifies_registrants(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    OutboundEmail.objects.all().delete()

    update_event(staff, event, online_url=LINK)

    assert len(_inbox(learner, NotificationKind.EVENT_UPDATED)) == 1
    [queued] = OutboundEmail.objects.filter(user=learner, kind=NotificationKind.EVENT_UPDATED)
    assert queued.subject == "Mixer: new join link"
    # The link itself never goes out in the notice.
    assert LINK not in queued.text
    assert LINK not in queued.subject
    [inbox] = _inbox(learner, NotificationKind.EVENT_UPDATED)
    assert inbox.title == "New join link: Mixer"
    assert inbox.body == "Mixer has a new join link. Check the event page."
    assert LINK not in inbox.body
    assert LINK not in inbox.title


def test_a_time_change_keeps_its_own_notice_next_to_the_link_notice(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    update_event(staff, event, online_url=LINK)

    later = event.starts_at + timedelta(hours=1)
    update_event(staff, event, starts_at=later, ends_at=later + timedelta(hours=1))

    inbox = {row.title: row.body for row in _inbox(learner, NotificationKind.EVENT_UPDATED)}
    assert inbox == {
        "New join link: Mixer": "Mixer has a new join link. Check the event page.",
        "Time or place changed: Mixer": (
            "Mixer has a new time or place. Check the event page for details."
        ),
    }


def test_removing_the_link_notifies_nobody(staff: User, club: Organization, learner: User) -> None:
    event = _published(staff, club, online_url=LINK)
    register_for_event(event, learner)
    OutboundEmail.objects.all().delete()

    update_event(staff, event, online_url="")

    event.refresh_from_db()
    assert event.online_url == ""
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()
    assert not OutboundEmail.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_a_change_to_an_event_that_has_ended_notifies_nobody(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    # The event is moved into the past after people signed up, so the change comes after it ended.
    ended = timezone.now() - timedelta(hours=3)
    Event.objects.filter(pk=event.pk).update(starts_at=ended, ends_at=ended + timedelta(hours=1))

    update_event(staff, event, online_url=LINK)
    update_event(staff, event, location="Hall B")

    event.refresh_from_db()
    assert event.online_url == LINK
    assert event.location == "Hall B"
    # A place change after the end is not news either, so the time or place notice is held back too.
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_a_new_link_on_a_draft_notifies_nobody(
    staff: User, club: Organization, learner: User
) -> None:
    event = create_event(
        staff, club, title="Draft talk", starts_at=START, ends_at=END, status="draft"
    )
    # A registration needs a published event, so the draft check is that the update sends nothing.
    update_event(staff, event, online_url=LINK)
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_a_join_link_change_is_audited_with_the_old_and_new_link(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club)

    update_event(staff, event, online_url=LINK)
    update_event(staff, event, online_url=LINK)
    update_event(staff, event, online_url="")

    rows = AuditEvent.objects.filter(
        action="event.online_link_changed", object_id=str(event.pk)
    ).order_by("at")
    # An unchanged link writes no row; a change writes the old and new link.
    assert [row.changes for row in rows] == [
        {"title": "Mixer", "online_url": ["", LINK]},
        {"title": "Mixer", "online_url": [LINK, ""]},
    ]


def test_a_series_link_change_with_no_dates_left_is_audited_on_the_series(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    # Every date was changed on its own, so the shared update moves no date and only the series.
    Event.objects.filter(series=series).update(series_detached=True)

    update_event_series_template(staff, series, online_url=LINK)

    [row] = AuditEvent.objects.filter(action="event.online_link_changed", object_id=str(series.pk))
    assert row.changes == {"title": "Lab", "online_url": ["", LINK]}


def test_a_non_manager_is_refused_before_a_bad_series_link_is_checked(
    staff: User, club: Organization, learner: User
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )

    with pytest.raises(PermissionDenied):
        update_event_series_template(learner, series, online_url="http://insecure.example.org/")


def test_a_series_detail_says_whether_one_date_was_changed_alone(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    first, second, *_rest = Event.objects.filter(series=series).order_by("starts_at")
    assert _client(staff).get(f"/api/v1/events/{first.pk}/").json()["series_detached"] is False

    update_event_series_occurrence(staff, series, second.pk, title="Lab, moved")

    assert _client(staff).get(f"/api/v1/events/{second.pk}/").json()["series_detached"] is True
    assert _client(staff).get(f"/api/v1/events/{first.pk}/").json()["series_detached"] is False


def test_accessibility_notes_and_free_food_notify_nobody_and_keep_the_calendar_sequence(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(staff, club)
    register_for_event(event, learner)
    sequence = event.calendar_sequence
    OutboundEmail.objects.all().delete()

    update_event(staff, event, accessibility_notes="Live captions on screen.", free_food=True)

    event.refresh_from_db()
    assert event.calendar_sequence == sequence
    assert not Notification.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()
    assert not OutboundEmail.objects.filter(kind=NotificationKind.EVENT_UPDATED).exists()


def test_the_link_stays_out_of_the_calendar_webhooks_and_the_public_event_data(
    staff: User, club: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[tuple[str, dict[str, Any]]] = []

    def record(kind: Any, *, object_id: str, data: dict[str, Any]) -> None:
        emitted.append((str(kind), data))

    event = _published(staff, club)
    monkeypatch.setattr(event_services, "emit_webhook_event", record)
    sequence = event.calendar_sequence

    update_event(staff, event, online_url=LINK)

    event.refresh_from_db()
    # A link change is not a calendar change: no webhook, no sequence bump.
    assert emitted == []
    assert event.calendar_sequence == sequence
    assert LINK.encode() not in events_calendar([event])
    assert "online_url" not in event_services._event_webhook_data(event)
    assert LINK not in str(event_services._event_webhook_data(event))


def test_a_series_gives_every_date_the_link_and_the_shared_details(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Friday lab",
        event_timezone="UTC",
        online_url=LINK,
        accessibility_notes="Quiet room on request.",
        free_food=True,
    )
    dates = list(Event.objects.filter(series=series))
    assert len(dates) == 4
    assert {date.online_url for date in dates} == {LINK}
    assert {date.free_food for date in dates} == {True}
    assert {date.accessibility_notes for date in dates} == {"Quiet room on request."}


def test_the_all_scope_refuses_an_http_link_and_changes_no_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    with pytest.raises(ValidationError):
        update_event_series_template(staff, series, online_url="http://insecure.example.org/")
    assert not Event.objects.filter(series=series).exclude(online_url="").exists()


def test_the_all_scope_sets_the_link_and_free_food_on_every_upcoming_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    update_event_series_template(staff, series, online_url=LINK, free_food=True)
    series.refresh_from_db()
    assert series.online_url == LINK
    assert series.free_food is True
    assert {date.online_url for date in Event.objects.filter(series=series)} == {LINK}
    assert {date.free_food for date in Event.objects.filter(series=series)} == {True}


def test_the_this_scope_changes_one_date_and_detaches_only_that_date(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Lab",
        event_timezone="UTC",
        online_url=LINK,
    )
    dates = list(Event.objects.filter(series=series).order_by("starts_at"))
    chosen = dates[1]

    update_event_series_occurrence(
        staff, series, chosen.pk, online_url="https://room.example.org/lab-2"
    )

    chosen.refresh_from_db()
    assert chosen.online_url == "https://room.example.org/lab-2"
    assert chosen.series_detached is True
    for other in dates:
        if other.pk != chosen.pk:
            other.refresh_from_db()
            assert other.online_url == LINK
            assert other.series_detached is False


def test_splitting_a_series_keeps_the_link_and_the_food_flag(
    staff: User, club: Organization
) -> None:
    series = create_event_series(
        staff,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Lab",
        event_timezone="UTC",
        online_url=LINK,
        free_food=True,
    )
    first = Event.objects.filter(series=series).order_by("starts_at").first()
    assert first is not None
    new_series = split_event_series(
        staff, series, first.pk, starts_at=first.starts_at + timedelta(hours=1)
    )
    assert new_series.online_url == LINK
    assert new_series.free_food is True


def test_lowering_capacity_below_registrations_names_the_capacity_field(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club)
    for index in range(2):
        register_for_event(event, User.objects.create_user(email=f"capacity-{index}@example.edu"))
    with pytest.raises(ValidationError) as refused:
        update_event(staff, event, capacity=1)
    assert refused.value.message_dict == {
        "capacity": ["Capacity cannot be below active registrations."]
    }


# --- API -----------------------------------------------------------------------------------------


@pytest.fixture
def officer(club: Organization) -> User:
    """An active officer of the hosting club."""
    user = User.objects.create_user(email="details-officer@example.edu")
    Membership.objects.create(
        organization=club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def other_club(staff: User) -> Organization:
    """A second active club, which may co-host the event."""
    return create_organization(staff, slug="details-other", name="Details Other")


@pytest.fixture
def co_host_officer(other_club: Organization) -> User:
    """An active officer of the co-hosting club only."""
    user = User.objects.create_user(email="details-co-host@example.edu")
    Membership.objects.create(
        organization=other_club,
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return user


@pytest.fixture
def media_root(settings: Any, tmp_path: Any) -> Any:
    """Store uploads in a temporary directory instead of the checkout."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


def _client(user: User) -> APIClient:
    """Return an API client signed in as ``user``."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _cover(actor: User, club: Organization) -> MediaAsset:
    """Upload an event cover for the club through the same service the API uses."""
    buffer = io.BytesIO()
    Image.new("RGB", (1600, 900), (30, 90, 160)).save(buffer, format="PNG")
    return upload_media(
        actor,
        club,
        kind=MediaAsset.Kind.EVENT_COVER,
        upload=SimpleUploadedFile("cover.png", buffer.getvalue(), content_type="image/png"),
        alt_text="",
    )


def test_an_officer_patches_the_details_and_a_bad_link_is_a_field_error(
    staff: User, club: Organization, officer: User
) -> None:
    event = _published(staff, club)
    client = _client(officer)

    saved = client.patch(
        f"/api/v1/events/{event.pk}/",
        {"online_url": LINK, "accessibility_notes": "Live captions.", "free_food": True},
        format="json",
    )

    assert saved.status_code == 200
    body = saved.json()
    assert body["online_url"] == LINK
    assert body["has_online_link"] is True
    assert body["accessibility_notes"] == "Live captions."
    assert body["free_food"] is True
    refused = client.patch(
        f"/api/v1/events/{event.pk}/",
        {"online_url": "http://insecure.example.org/"},
        format="json",
    )
    assert refused.status_code == 400
    assert refused.json() == {"online_url": ["Use a link that starts with https://."]}
    event.refresh_from_db()
    assert event.online_url == LINK


def test_the_link_shows_only_to_registered_people_and_the_events_managers(
    staff: User,
    club: Organization,
    officer: User,
    co_host_officer: User,
    other_club: Organization,
    learner: User,
) -> None:
    event = _published(staff, club, online_url=LINK, capacity=2, waitlist_enabled=True)
    add_co_host(officer, event, other_club)
    registered = User.objects.create_user(email="details-registered@example.edu")
    filler = User.objects.create_user(email="details-filler@example.edu")
    waiting = User.objects.create_user(email="details-waiting@example.edu")
    register_for_event(event, registered)
    register_for_event(event, filler)
    waitlisted = register_for_event(event, waiting)
    assert waitlisted.status == Registration.Status.WAITLISTED
    url = f"/api/v1/events/{event.pk}/"

    anonymous = APIClient().get(url)
    assert anonymous.status_code in (401, 403)
    assert LINK.encode() not in anonymous.content
    assert _client(learner).get(url).json()["online_url"] is None
    assert _client(learner).get(url).json()["has_online_link"] is True
    assert _client(waiting).get(url).json()["online_url"] is None
    assert _client(registered).get(url).json()["online_url"] == LINK
    assert _client(officer).get(url).json()["online_url"] == LINK
    assert _client(co_host_officer).get(url).json()["online_url"] == LINK
    assert _client(staff).get(url).json()["online_url"] == LINK


def test_a_person_offered_a_spot_sees_no_link_until_they_claim_it(
    staff: User, club: Organization, learner: User
) -> None:
    event = _published(
        staff,
        club,
        online_url=LINK,
        capacity=1,
        waitlist_enabled=True,
        waitlist_mode=Event.WaitlistMode.OFFER,
    )
    holder = User.objects.create_user(email="details-holder@example.edu")
    holding = register_for_event(event, holder)
    offered = register_for_event(event, learner)
    assert offered.status == Registration.Status.WAITLISTED
    cancel_registration(holder, holding)
    offered.refresh_from_db()
    assert offered.status == Registration.Status.OFFERED

    body = _client(learner).get(f"/api/v1/events/{event.pk}/").json()

    assert body["online_url"] is None
    assert body["has_online_link"] is True

    claim_offer(learner, event)

    claimed = _client(learner).get(f"/api/v1/events/{event.pk}/").json()
    assert claimed["online_url"] == LINK


def test_the_public_token_event_data_never_carries_the_link(
    staff: User, club: Organization
) -> None:
    event = _published(staff, club, online_url=LINK, free_food=True)
    _token, raw = issue_api_token(staff, name="Reporting", scopes=[ApiScope.READ_EVENTS])
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")

    listed = client.get("/api/v1/events/").json()["results"]
    row = next(item for item in listed if item["id"] == str(event.pk))
    assert "online_url" not in row
    assert "free_food" not in row
    detail = client.get(f"/api/v1/events/{event.pk}/")
    assert detail.status_code == 200
    assert "online_url" not in detail.json()
    assert LINK.encode() not in detail.content


def test_the_list_carries_free_food_but_never_the_link_and_filters_on_it(
    staff: User, club: Organization, learner: User
) -> None:
    _published(staff, club, title="Pizza social", free_food=True, online_url=LINK)
    _published(staff, club, title="Quiet study", free_food=False)
    client = _client(learner)

    rows = client.get("/api/v1/events/").json()["results"]
    by_title = {row["title"]: row for row in rows}
    assert by_title["Pizza social"]["free_food"] is True
    assert by_title["Quiet study"]["free_food"] is False
    assert all("online_url" not in row for row in rows)

    filtered = client.get("/api/v1/events/", {"free_food": "true"}).json()["results"]
    assert [row["title"] for row in filtered] == ["Pizza social"]


def test_text_search_never_matches_the_link(staff: User, club: Organization, learner: User) -> None:
    event = _published(staff, club, title="Space talk", online_url=LINK)

    found = _client(learner).get("/api/v1/events/", {"q": "meet.example.org"}).json()["results"]

    assert str(event.pk) not in [row["id"] for row in found]


def test_cover_id_is_for_the_people_who_run_the_event(
    staff: User, club: Organization, officer: User, learner: User, media_root: Any
) -> None:
    event = _published(staff, club)
    cover = _cover(officer, club)
    update_event(officer, event, cover_id=cover.pk)
    url = f"/api/v1/events/{event.pk}/"

    assert _client(learner).get(url).json()["cover_id"] is None
    assert _client(officer).get(url).json()["cover_id"] == str(cover.pk)


def test_a_series_api_create_gives_every_date_the_details(staff: User, club: Organization) -> None:
    response = _client(staff).post(
        "/api/v1/event-series/",
        {
            "organization": str(club.pk),
            "rrule": "FREQ=WEEKLY;BYDAY=TU;COUNT=3",
            "title": "Friday lab",
            "starts_at": START.isoformat(),
            "ends_at": END.isoformat(),
            "timezone": "UTC",
            "online_url": LINK,
            "accessibility_notes": "Quiet room on request.",
            "free_food": True,
        },
        format="json",
    )

    assert response.status_code == 201
    series = EventSeries.objects.get(pk=response.json()["id"])
    assert series.online_url == LINK
    assert series.free_food is True
    dates = Event.objects.filter(series=series)
    assert dates.count() == 3
    assert {date.online_url for date in dates} == {LINK}
    assert {date.free_food for date in dates} == {True}


def test_the_series_scopes_take_the_link_and_refuse_a_bad_one(
    staff: User, club: Organization, officer: User, co_host_officer: User, other_club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    url = f"/api/v1/event-series/{series.pk}/"
    first, second, *_rest = Event.objects.filter(series=series).order_by("starts_at")

    bad_all = _client(officer).patch(
        f"{url}?scope=all", {"online_url": "http://insecure.example.org/"}, format="json"
    )
    assert bad_all.status_code == 400
    assert bad_all.json() == {"online_url": ["Use a link that starts with https://."]}

    one = _client(officer).patch(
        f"{url}?scope=this&occurrence={second.pk}",
        {"online_url": "https://room.example.org/lab-2"},
        format="json",
    )
    assert one.status_code == 200
    assert one.json()["online_url"] == "https://room.example.org/lab-2"
    assert one.json()["has_online_link"] is True

    everyone = _client(officer).patch(
        f"{url}?scope=all", {"online_url": LINK, "free_food": True}, format="json"
    )
    assert everyone.status_code == 200
    first.refresh_from_db()
    assert first.online_url == LINK
    assert first.free_food is True

    # Series changes are the hosting club's to make. A co-host's officers may run the event, but
    # a series date is refused for them, as every other series change is.
    refused = _client(co_host_officer).patch(
        f"{url}?scope=this&occurrence={first.pk}", {"free_food": True}, format="json"
    )
    assert refused.status_code == 403


def test_a_non_manager_gets_403_for_a_bad_series_link_not_400(
    staff: User, club: Organization, co_host_officer: User
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )

    refused = _client(co_host_officer).patch(
        f"/api/v1/event-series/{series.pk}/?scope=all",
        {"online_url": "http://insecure.example.org/"},
        format="json",
    )
    assert refused.status_code == 403

    # The manager check comes before the body is read, so any bad body is refused the same way.
    too_long = _client(co_host_officer).patch(
        f"/api/v1/event-series/{series.pk}/?scope=all",
        {"title": "x" * 300},
        format="json",
    )
    assert too_long.status_code == 403


def test_a_co_host_officer_is_refused_a_repeating_date_through_the_api(
    staff: User, club: Organization, officer: User, co_host_officer: User, other_club: Organization
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    first = Event.objects.filter(series=series).order_by("starts_at").first()
    assert first is not None
    add_co_host(officer, first, other_club)

    refused = _client(co_host_officer).patch(
        f"/api/v1/events/{first.pk}/", {"location": "Hall B"}, format="json"
    )

    assert refused.status_code == 403
    first.refresh_from_db()
    assert first.location != "Hall B"


def test_a_co_host_officer_can_still_edit_a_single_event(
    staff: User, club: Organization, officer: User, co_host_officer: User, other_club: Organization
) -> None:
    event = _published(staff, club)
    add_co_host(officer, event, other_club)

    saved = _client(co_host_officer).patch(
        f"/api/v1/events/{event.pk}/", {"location": "Hall B"}, format="json"
    )

    assert saved.status_code == 200
    event.refresh_from_db()
    assert event.location == "Hall B"


def test_a_host_officer_can_edit_a_repeating_date_through_the_api(
    staff: User, club: Organization, officer: User
) -> None:
    series = create_event_series(
        staff, club, rrule=WEEKLY, starts_at=START, ends_at=END, title="Lab", event_timezone="UTC"
    )
    first = Event.objects.filter(series=series).order_by("starts_at").first()
    assert first is not None

    saved = _client(officer).patch(
        f"/api/v1/events/{first.pk}/", {"location": "Hall B"}, format="json"
    )

    assert saved.status_code == 200
    first.refresh_from_db()
    assert first.location == "Hall B"
