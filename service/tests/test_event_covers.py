"""Event cover images: who may upload and attach them, how they follow a series, and what is kept.

A cover is an event-cover upload of the hosting club. Only that club's officers and staff may
upload it or change it; a co-host's officers may run the event but not change its image.
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.events import services as events_services
from engage.events.models import Event, EventSeries
from engage.events.services import (
    add_co_host,
    create_event,
    create_event_series,
    publish_event,
    split_event_series,
    update_event,
    update_event_series_template,
)
from engage.media.models import MediaAsset
from engage.media.services import ORPHAN_RETENTION, purge_unreferenced_media, upload_media
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_membership_for_staff, create_organization

pytestmark = pytest.mark.django_db


def _next_tuesday_evening() -> datetime:
    """Return the first Tuesday at 18:00 UTC that is at least ten days away."""
    day = timezone.now() + timedelta(days=10)
    days_ahead = (1 - day.weekday()) % 7
    return (day + timedelta(days=days_ahead)).replace(hour=18, minute=0, second=0, microsecond=0)


START = _next_tuesday_evening()
END = START + timedelta(hours=2)
WEEKLY = "FREQ=WEEKLY;BYDAY=TU;COUNT=4"


# --- helpers -----------------------------------------------------------------------------------


def _png(size: tuple[int, int] = (1600, 900)) -> bytes:
    """Return a PNG of flat colour, the kind of image an officer would upload."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 90, 160)).save(buffer, format="PNG")
    return buffer.getvalue()


def _cover(actor: User, org: Organization, kind: str = MediaAsset.Kind.EVENT_COVER) -> MediaAsset:
    """Upload an image for a club through the same service the API uses."""
    return upload_media(
        actor,
        org,
        kind=kind,
        upload=SimpleUploadedFile("cover.png", _png(), content_type="image/png"),
        alt_text="A wide photo of the lab" if kind == MediaAsset.Kind.ORG_COVER else "",
    )


def _backdate(asset: MediaAsset, days: int) -> None:
    """Make an asset look as old as the purge needs before it may delete it."""
    MediaAsset.objects.filter(pk=asset.pk).update(
        created_at=timezone.now() - timedelta(days=days),
        orphaned_at=None,
    )


@pytest.fixture
def media_root(settings: Any, tmp_path: Any) -> Any:
    """Store uploads in a temporary directory instead of the checkout."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def staff(db: None) -> User:
    return User.objects.create_user(email="covers-staff@example.edu", is_staff=True)


@pytest.fixture
def club(staff: User) -> Organization:
    return create_organization(staff, slug="robotics", name="Robotics Club")


@pytest.fixture
def officer(staff: User, club: Organization) -> User:
    user = User.objects.create_user(email="covers-officer@example.edu")
    create_membership_for_staff(staff, club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def member(staff: User, club: Organization) -> User:
    user = User.objects.create_user(email="covers-member@example.edu")
    create_membership_for_staff(staff, club, user)
    return user


@pytest.fixture
def learner(db: None) -> User:
    return User.objects.create_user(email="covers-learner@example.edu")


@pytest.fixture
def other_club(staff: User) -> Organization:
    return create_organization(staff, slug="chess", name="Chess Club")


@pytest.fixture
def other_officer(staff: User, other_club: Organization) -> User:
    user = User.objects.create_user(email="covers-chess@example.edu")
    create_membership_for_staff(staff, other_club, user, role=Membership.Role.OFFICER)
    return user


@pytest.fixture
def event(officer: User, club: Organization, media_root: Any) -> Event:
    return create_event(officer, club, title="Rover night", starts_at=START, ends_at=END)


# --- upload -------------------------------------------------------------------------------------


def test_only_the_hosting_clubs_officers_and_staff_may_upload_an_event_cover(
    staff: User,
    officer: User,
    member: User,
    learner: User,
    other_officer: User,
    club: Organization,
    media_root: Any,
) -> None:
    _cover(officer, club)
    _cover(staff, club)
    for outsider in (member, learner, other_officer):
        with pytest.raises(PermissionDenied):
            _cover(outsider, club)


def test_upload_endpoint_accepts_event_covers_from_officers_only(
    officer: User, member: User, other_officer: User, club: Organization, media_root: Any
) -> None:
    def post(user: User) -> Any:
        api = APIClient()
        api.force_authenticate(user)
        return api.post(
            "/api/v1/media/",
            {
                "organization": str(club.pk),
                "kind": "event_cover",
                "file": SimpleUploadedFile("c.png", _png(), content_type="image/png"),
            },
            format="multipart",
        )

    assert post(member).status_code == 403
    assert post(other_officer).status_code == 403
    res = post(officer)
    assert res.status_code == 201, res.content
    assert res.json()["kind"] == "event_cover"


def test_event_cover_alt_text_is_optional(
    officer: User, club: Organization, media_root: Any
) -> None:
    asset = _cover(officer, club)
    assert asset.alt_text == ""


# --- attaching and removing ---------------------------------------------------------------------


def test_host_officer_attaches_and_removes_a_cover_and_the_change_is_audited(
    officer: User, event: Event, club: Organization, media_root: Any
) -> None:
    cover = _cover(officer, club)
    updated = update_event(officer, event, cover_id=cover.pk)
    assert updated.cover_id == cover.pk
    assert updated.cover_url == cover.url

    update_event(officer, event, cover_id=None)
    event.refresh_from_db()
    assert event.cover_id is None
    assert event.cover_url is None
    cover.refresh_from_db()
    assert cover.orphaned_at is not None

    actions = AuditEvent.objects.filter(action="event.image_changed", object_id=str(event.pk))
    # attach, then remove
    assert actions.count() == 2


def test_a_cover_of_another_club_or_of_the_wrong_kind_is_refused(
    officer: User,
    other_officer: User,
    event: Event,
    club: Organization,
    other_club: Organization,
    media_root: Any,
) -> None:
    foreign = _cover(other_officer, other_club)
    with pytest.raises(ValidationError, match="uploaded for this club"):
        update_event(officer, event, cover_id=foreign.pk)
    logo = _cover(officer, club, MediaAsset.Kind.ORG_LOGO)
    with pytest.raises(ValidationError, match="uploaded for this club"):
        update_event(officer, event, cover_id=logo.pk)
    event.refresh_from_db()
    assert event.cover_id is None


def test_a_co_host_officer_can_run_the_event_but_not_change_its_cover(
    staff: User,
    officer: User,
    member: User,
    club: Organization,
    event: Event,
    media_root: Any,
) -> None:
    partner = create_organization(staff, slug="kitchen", name="Kitchen Club")
    partner_officer = User.objects.create_user(email="covers-kitchen@example.edu")
    create_membership_for_staff(staff, partner, partner_officer, role=Membership.Role.OFFICER)
    add_co_host(staff, event, partner)
    cover = _cover(officer, club)
    with pytest.raises(PermissionDenied, match="hosting club"):
        update_event(partner_officer, event, cover_id=cover.pk)
    event.refresh_from_db()
    assert event.cover_id is None


def test_a_co_host_can_save_an_event_whose_cover_is_unchanged(
    staff: User, officer: User, club: Organization, event: Event, media_root: Any
) -> None:
    partner = create_organization(staff, slug="kitchen-unchanged", name="Kitchen Club")
    partner_officer = User.objects.create_user(email="covers-unchanged@example.edu")
    create_membership_for_staff(staff, partner, partner_officer, role=Membership.Role.OFFICER)
    add_co_host(staff, event, partner)
    api = APIClient()
    api.force_authenticate(partner_officer)
    path = f"/api/v1/events/{event.pk}/"

    # The event has no image, and the form sends the empty cover along with the title.
    no_cover = api.patch(path, {"title": "Kitchen night", "cover_id": None}, format="json")
    assert no_cover.status_code == 200, no_cover.content

    # The club's officer attaches an image; the co-host's next save resends the same image.
    cover = _cover(officer, club)
    update_event(officer, event, cover_id=cover.pk)
    same_cover = api.patch(
        path, {"title": "Kitchen night 2", "cover_id": str(cover.pk)}, format="json"
    )
    assert same_cover.status_code == 200, same_cover.content
    event.refresh_from_db()
    assert event.cover_id == cover.pk


def test_a_cover_only_change_does_not_bump_the_calendar_sequence(
    officer: User, event: Event, club: Organization, media_root: Any
) -> None:
    before = event.calendar_sequence
    cover = _cover(officer, club)
    update_event(officer, event, cover_id=cover.pk)
    event.refresh_from_db()
    assert event.calendar_sequence == before


def test_event_api_creates_patches_and_reads_covers(
    officer: User, club: Organization, media_root: Any
) -> None:
    cover = _cover(officer, club)
    api = APIClient()
    api.force_authenticate(officer)
    body = {
        "organization": str(club.pk),
        "title": "Rover night",
        "starts_at": START.isoformat(),
        "ends_at": END.isoformat(),
        "cover_id": str(cover.pk),
    }
    created = api.post("/api/v1/events/", body, format="json")
    assert created.status_code == 201, created.content
    assert created.json()["cover_url"] == cover.url
    event_id = created.json()["id"]

    assert api.get(f"/api/v1/events/{event_id}/").json()["cover_url"] == cover.url
    removed = api.patch(f"/api/v1/events/{event_id}/", {"cover_id": None}, format="json")
    assert removed.status_code == 200, removed.content
    assert removed.json()["cover_url"] is None


def test_api_refuses_a_foreign_cover_with_a_field_error(
    officer: User, other_officer: User, club: Organization, event: Event, other_club: Organization
) -> None:
    foreign = _cover(other_officer, other_club)
    api = APIClient()
    api.force_authenticate(officer)
    res = api.patch(f"/api/v1/events/{event.pk}/", {"cover_id": str(foreign.pk)}, format="json")
    assert res.status_code == 400
    assert "cover_id" in res.json()


def test_event_lists_carry_cover_url_and_resolve_covers_without_per_row_queries(
    officer: User, club: Organization, media_root: Any
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    cover = _cover(officer, club)

    def make(index: int) -> None:
        create_event(
            officer,
            club,
            title=f"Night {index}",
            starts_at=START + timedelta(days=index),
            ends_at=END + timedelta(days=index),
            cover_id=cover.pk,
        )

    make(0)
    with CaptureQueriesContext(connection) as one:
        assert api.get("/api/v1/events/").status_code == 200
    for index in range(1, 6):
        make(index)
    with CaptureQueriesContext(connection) as six:
        res = api.get("/api/v1/events/")
    assert res.status_code == 200
    rows = res.json()["results"]
    assert len(rows) == 6
    assert all(row["cover_url"] == cover.url for row in rows)
    assert len(six) == len(one)


def test_cover_url_is_null_when_the_event_has_no_cover(
    officer: User, event: Event, media_root: Any
) -> None:
    api = APIClient()
    api.force_authenticate(officer)
    res = api.get(f"/api/v1/events/{event.pk}/")
    assert res.status_code == 200
    assert "cover_url" in res.json()
    assert res.json()["cover_url"] is None


# --- series -------------------------------------------------------------------------------------


@pytest.fixture
def series(officer: User, club: Organization, media_root: Any) -> EventSeries:
    return create_event_series(
        officer,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Friday lab",
        event_timezone="UTC",
    )


def test_a_series_created_with_a_cover_gives_every_date_that_cover(
    officer: User, club: Organization, media_root: Any
) -> None:
    cover = _cover(officer, club)
    series = create_event_series(
        officer,
        club,
        rrule=WEEKLY,
        starts_at=START,
        ends_at=END,
        title="Friday lab",
        event_timezone="UTC",
        cover_id=cover.pk,
    )
    dates = list(Event.objects.filter(series=series))
    assert dates
    assert {date.cover_id for date in dates} == {cover.pk}
    assert series.cover_id == cover.pk


def test_all_events_edit_sets_and_removes_the_cover_on_every_upcoming_date(
    officer: User, club: Organization, series: EventSeries, media_root: Any
) -> None:
    cover = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=cover.pk)
    series.refresh_from_db()
    assert series.cover_id == cover.pk
    assert {date.cover_id for date in Event.objects.filter(series=series)} == {cover.pk}

    update_event_series_template(officer, series, cover_id=None)
    series.refresh_from_db()
    assert series.cover_id is None
    assert {date.cover_id for date in Event.objects.filter(series=series)} == {None}


def test_all_events_edit_refuses_a_foreign_cover_and_changes_no_date(
    officer: User,
    other_officer: User,
    other_club: Organization,
    club: Organization,
    series: EventSeries,
    media_root: Any,
) -> None:
    own = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=own.pk)
    foreign = _cover(other_officer, other_club)
    with pytest.raises(ValidationError):
        update_event_series_template(officer, series, cover_id=foreign.pk)
    series.refresh_from_db()
    assert series.cover_id == own.pk
    assert {date.cover_id for date in Event.objects.filter(series=series)} == {own.pk}


def test_splitting_a_series_gives_the_new_series_the_same_cover(
    officer: User, club: Organization, series: EventSeries, media_root: Any
) -> None:
    cover = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=cover.pk)
    series.refresh_from_db()
    first = Event.objects.filter(series=series).order_by("starts_at").first()
    assert first is not None
    new_series = split_event_series(
        officer, series, first.pk, starts_at=first.starts_at + timedelta(hours=1)
    )
    assert new_series.pk != series.pk
    assert new_series.cover_id == cover.pk


def test_series_api_creates_with_a_cover_and_the_all_scope_sets_it(
    officer: User, club: Organization, media_root: Any
) -> None:
    cover = _cover(officer, club)
    api = APIClient()
    api.force_authenticate(officer)
    created = api.post(
        "/api/v1/event-series/",
        {
            "organization": str(club.pk),
            "rrule": "FREQ=WEEKLY;BYDAY=TU;COUNT=3",
            "title": "Friday lab",
            "starts_at": START.isoformat(),
            "ends_at": END.isoformat(),
            "timezone": "UTC",
            "cover_id": str(cover.pk),
        },
        format="json",
    )
    assert created.status_code == 201, created.content
    series_id = created.json()["id"]
    assert {date.cover_id for date in Event.objects.filter(series_id=series_id)} == {cover.pk}

    other = _cover(officer, club)
    res = api.patch(
        f"/api/v1/event-series/{series_id}/?scope=all", {"cover_id": str(other.pk)}, format="json"
    )
    assert res.status_code == 200, res.content
    assert {date.cover_id for date in Event.objects.filter(series_id=series_id)} == {other.pk}


# --- purge guard --------------------------------------------------------------------------------


def test_purge_keeps_a_cover_that_an_event_or_a_series_still_uses(
    officer: User, club: Organization, event: Event, series: EventSeries, media_root: Any
) -> None:
    on_event = _cover(officer, club)
    update_event(officer, event, cover_id=on_event.pk)
    on_series = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=on_series.pk)
    # Leave the series holding the cover with no dates pointing at it, so only the series refers.
    Event.objects.filter(series=series).update(cover=None)
    for asset in (on_event, on_series):
        _backdate(asset, ORPHAN_RETENTION.days + 30)

    later = timezone.now() + timedelta(days=60)
    assert purge_unreferenced_media(now=later) == 0
    assert MediaAsset.objects.filter(pk=on_event.pk).exists()
    assert MediaAsset.objects.filter(pk=on_series.pk).exists()


def test_a_removed_event_cover_is_purged_after_the_retention_period(
    officer: User, club: Organization, event: Event, media_root: Any
) -> None:
    cover = _cover(officer, club)
    update_event(officer, event, cover_id=cover.pk)
    update_event(officer, event, cover_id=None)
    _backdate(cover, ORPHAN_RETENTION.days + 1)
    MediaAsset.objects.filter(pk=cover.pk).update(orphaned_at=timezone.now() - ORPHAN_RETENTION)
    assert purge_unreferenced_media(now=timezone.now() + timedelta(days=1)) == 1
    assert not MediaAsset.objects.filter(pk=cover.pk).exists()


def test_a_removed_event_cover_is_orphaned_only_once_nothing_uses_it(
    officer: User, club: Organization, event: Event, media_root: Any
) -> None:
    cover = _cover(officer, club)
    update_event(officer, event, cover_id=cover.pk)
    other = create_event(
        officer, club, title="Other", starts_at=START, ends_at=END, cover_id=cover.pk
    )
    update_event(officer, event, cover_id=None)
    cover.refresh_from_db()
    assert cover.orphaned_at is None
    assert Event.objects.get(pk=other.pk).cover_id == cover.pk

    update_event(officer, other, cover_id=None)
    cover.refresh_from_db()
    assert cover.orphaned_at is not None


def test_a_series_cover_a_standalone_event_still_uses_is_not_orphaned(
    officer: User, club: Organization, series: EventSeries, media_root: Any
) -> None:
    cover = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=cover.pk)
    standalone = create_event(
        officer, club, title="Standalone", starts_at=START, ends_at=END, cover_id=cover.pk
    )
    update_event_series_template(officer, series, cover_id=None)
    cover.refresh_from_db()
    assert cover.orphaned_at is None
    assert Event.objects.get(pk=standalone.pk).cover_id == cover.pk

    update_event(officer, standalone, cover_id=None)
    cover.refresh_from_db()
    assert cover.orphaned_at is not None


# --- PostgreSQL row locks ------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_attach_and_purge_of_the_same_event_cover_never_leave_a_dangling_cover(
    officer: User,
    club: Organization,
    event: Event,
    media_root: Any,
    race: Callable[..., list[BaseException | None]],
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    asset = _cover(officer, club)
    _backdate(asset, ORPHAN_RETENTION.days + 30)
    pk = asset.pk
    event_pk = event.pk

    outcomes = race(
        lambda: update_event(officer, Event.objects.get(pk=event_pk), cover_id=pk),
        lambda: purge_unreferenced_media(now=timezone.now()),
    )

    attach_error = outcomes[0]
    assert outcomes[1] is None
    if attach_error is not None:
        assert isinstance(attach_error, ValidationError)
    event.refresh_from_db()
    if MediaAsset.objects.filter(pk=pk).exists():
        assert event.cover_id == pk
    else:
        assert event.cover_id is None
        assert attach_error is not None


@pytest.mark.django_db(transaction=True)
def test_a_series_cover_change_and_a_one_date_cover_change_do_not_deadlock(
    officer: User,
    club: Organization,
    series: EventSeries,
    media_root: Any,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A series-wide cover change races a one-date change that replaces the same old cover.

    The series change must lock its dates before it touches the club's images, the order the
    one-date change uses. The wait below holds the series change just before it locks the dates,
    so the one-date change always reaches the shared old cover first. If the orders differ, the
    two transactions wait on each other and PostgreSQL aborts one with a deadlock.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    old = _cover(officer, club)
    update_event_series_template(officer, series, cover_id=old.pk)
    new_series_cover = _cover(officer, club)
    single_cover = _cover(officer, club)
    series_pk = series.pk
    date_pk = (
        Event.objects.filter(series=series).order_by("starts_at", "pk").values_list("pk", flat=True)
    ).first()
    assert date_pk is not None

    real_lock_dates = events_services._lock_dates

    def wait_then_lock_dates(dates: Any) -> None:
        time.sleep(0.5)
        real_lock_dates(dates)

    monkeypatch.setattr(events_services, "_lock_dates", wait_then_lock_dates)

    outcomes = race(
        lambda: update_event_series_template(
            officer, EventSeries.objects.get(pk=series_pk), cover_id=new_series_cover.pk
        ),
        lambda: update_event(officer, Event.objects.get(pk=date_pk), cover_id=single_cover.pk),
    )

    assert outcomes == [None, None]
    assert EventSeries.objects.get(pk=series_pk).cover_id == new_series_cover.pk
    covers = set(Event.objects.filter(series_id=series_pk).values_list("cover_id", flat=True))
    assert covers <= {new_series_cover.pk, single_cover.pk}
    assert MediaAsset.objects.get(pk=old.pk).orphaned_at is not None


@pytest.mark.django_db(transaction=True)
def test_creating_an_event_and_a_series_cover_change_with_one_picture_do_not_deadlock(
    officer: User,
    club: Organization,
    series: EventSeries,
    media_root: Any,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new event and a series change that both use one picture take the club, then the picture.

    Each transaction waits after it locks the club, so the other reaches for the club while it is
    held. Before the fix the new event took the picture first and then waited for the club, while
    the series change held the club and waited for the picture.
    """
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    shared = _cover(officer, club)
    series_pk = series.pk
    club_pk = club.pk
    real_lock_organization = events_services._lock_organization

    def wait_after_lock(organization_pk: Any) -> None:
        real_lock_organization(organization_pk)
        time.sleep(0.5)

    monkeypatch.setattr(events_services, "_lock_organization", wait_after_lock)

    outcomes = race(
        lambda: update_event_series_template(
            officer, EventSeries.objects.get(pk=series_pk), cover_id=shared.pk
        ),
        lambda: create_event(
            officer,
            Organization.objects.get(pk=club_pk),
            title="Picnic with a picture",
            starts_at=START,
            ends_at=END,
            cover_id=shared.pk,
        ),
    )

    assert outcomes == [None, None]
    assert EventSeries.objects.get(pk=series_pk).cover_id == shared.pk
    assert Event.objects.filter(title="Picnic with a picture", cover_id=shared.pk).exists()


def test_publishing_an_event_with_a_cover_keeps_the_cover(
    officer: User, club: Organization, media_root: Any
) -> None:
    cover = _cover(officer, club)
    event = create_event(
        officer, club, title="Open lab", starts_at=START, ends_at=END, cover_id=cover.pk
    )
    publish_event(officer, event)
    event.refresh_from_db()
    assert event.cover_id == cover.pk
    assert Event.objects.get(pk=event.pk).cover_url == cover.url
