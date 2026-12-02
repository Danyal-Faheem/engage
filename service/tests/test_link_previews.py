"""Link previews: Open Graph tags on public event and club pages, while ENGAGE_LINK_PREVIEWS is on.

A public event or club gets its title, date, club and picture. Every other page gets no tags,
members-only events included.
"""

from __future__ import annotations

import io
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from PIL import Image

from engage.accounts.models import User
from engage.events.models import Event
from engage.events.services import cancel_event, create_event, publish_event
from engage.media.models import MediaAsset
from engage.media.services import upload_media
from engage.organizations.models import Organization
from engage.organizations.services import create_organization
from engage.project.previews import _absolute_image, preview_tags

BASE = "https://engage.example.edu"
ROBOTICS_TITLE = "Robotics Night"
CLUB_NAME = "Robotics Society"
ROOM = "Room 204 Secret Annex"


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff member, who may create clubs and events and upload their pictures."""
    return User.objects.create_user(
        email="staff-preview@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def previews_on(settings: Any, tmp_path: Any) -> Any:
    """Turn link previews on with a public origin, and store uploads in a temporary folder."""
    settings.ENGAGE_LINK_PREVIEWS = True
    settings.ENGAGE_PUBLIC_BASE_URL = BASE
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return settings


def _png() -> bytes:
    """Return a small PNG of flat colour."""
    buffer = io.BytesIO()
    Image.new("RGB", (1600, 900), (30, 90, 160)).save(buffer, format="PNG")
    return buffer.getvalue()


def _upload(actor: User, club: Organization, kind: str) -> MediaAsset:
    """Upload a picture for a club through the same service the API uses."""
    return upload_media(
        actor,
        club,
        kind=kind,
        upload=SimpleUploadedFile("picture.png", _png(), content_type="image/png"),
        alt_text="A wide photo of the lab" if kind == MediaAsset.Kind.ORG_COVER else "",
    )


def _club(actor: User, **overrides: Any) -> Organization:
    """Create a listed, active club."""
    values: dict[str, Any] = {"slug": "robotics", "name": CLUB_NAME, **overrides}
    return create_organization(actor, **values)


def _event(
    actor: User,
    club: Organization,
    *,
    title: str = ROBOTICS_TITLE,
    audience: str | None = None,
    cover: MediaAsset | None = None,
    publish: bool = True,
) -> Event:
    """Create an event that starts on 4 December 2030 at 18:00 UTC, optionally published."""
    start = datetime(2030, 12, 4, 18, 0, tzinfo=UTC)
    event = create_event(
        actor,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        location=ROOM,
        audience=audience,
        cover_id=cover.pk if cover is not None else None,
    )
    return publish_event(actor, event) if publish else event


def _html(client: Client, path: str) -> str:
    """Fetch the SPA page for a path and return its HTML."""
    return client.get(path).content.decode("utf-8")


def _title(html: str) -> str:
    """Return the text of the page's own title element.

    Args:
        html: The served page.

    Returns:
        The text between ``<title>`` and ``</title>``.
    """
    match = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
    assert match is not None
    return match.group(1)


@pytest.mark.django_db
def test_no_tags_while_the_setting_is_off(client: Client, settings: Any, staff: User) -> None:
    """With ENGAGE_LINK_PREVIEWS off, a public event page is served exactly as before."""
    settings.ENGAGE_LINK_PREVIEWS = False
    club = _club(staff)
    event = _event(staff, club)

    html = _html(client, f"/events/{event.pk}")

    assert "og:" not in html
    assert preview_tags(f"/events/{event.pk}") == ""


@pytest.mark.django_db
def test_public_event_shows_title_date_club_and_its_picture(
    client: Client, previews_on: Any, staff: User
) -> None:
    """A public event's preview names its title, date, time, zone and club, and its picture."""
    club = _club(staff)
    cover = _upload(staff, club, MediaAsset.Kind.EVENT_COVER)
    event = _event(staff, club, cover=cover)

    html = _html(client, f"/events/{event.pk}")

    assert html.count("<title>") == 1
    assert '<meta property="og:site_name" content="Engage">' in html
    assert '<meta property="og:type" content="website">' in html
    assert '<meta property="og:title" content="Robotics Night">' in html
    assert (
        '<meta property="og:description" content="Wed 4 Dec, 18:00–20:00 (UTC) · Robotics Society">'
        in html
    )
    assert f'<meta property="og:url" content="{BASE}/events/{event.pk}">' in html
    assert f'<meta property="og:image" content="{BASE}{cover.url}">' in html
    assert '<meta name="twitter:card" content="summary_large_image">' in html
    assert 'id="engage-theme"' in html


@pytest.mark.django_db
def test_the_page_keeps_its_own_title(client: Client, previews_on: Any, staff: User) -> None:
    """Link previews add Open Graph tags and leave the page's own title exactly as it is."""
    club = _club(staff)
    event = _event(staff, club)
    for path in (f"/events/{event.pk}", "/clubs/robotics"):
        previews_on.ENGAGE_LINK_PREVIEWS = False
        plain_title = _title(_html(client, path))
        previews_on.ENGAGE_LINK_PREVIEWS = True
        html = _html(client, path)

        assert 'property="og:title"' in html
        assert html.count("<title>") == 1
        assert _title(html) == plain_title


@pytest.mark.django_db
def test_public_event_preview_never_shows_place_or_description(
    client: Client, previews_on: Any, staff: User
) -> None:
    """The location and the description stay out of a public preview."""
    club = _club(staff)
    event = _event(staff, club)
    Event.objects.filter(pk=event.pk).update(description="Bring a laptop and a tripod")

    html = _html(client, f"/events/{event.pk}")

    assert ROOM not in html
    assert "Bring a laptop" not in html


@pytest.mark.django_db
def test_event_without_a_picture_uses_the_club_cover_then_its_logo(
    client: Client, previews_on: Any, staff: User
) -> None:
    """With no event picture, the club cover is used, and then the club logo."""
    club = _club(staff)
    club.cover = _upload(staff, club, MediaAsset.Kind.ORG_COVER)
    club.save(update_fields=["cover"])
    event = _event(staff, club)
    assert f'og:image" content="{BASE}{club.cover.url}"' in _html(client, f"/events/{event.pk}")

    club.cover = None
    club.logo = _upload(staff, club, MediaAsset.Kind.ORG_LOGO)
    club.save(update_fields=["cover", "logo"])
    assert f'og:image" content="{BASE}{club.logo.url}"' in _html(client, f"/events/{event.pk}")


@pytest.mark.django_db
def test_event_time_is_read_in_the_event_time_zone(
    client: Client, previews_on: Any, staff: User
) -> None:
    """A summer event in London shows London clock times, one hour ahead of UTC."""
    club = _club(staff)
    start = datetime(2030, 6, 4, 18, 0, tzinfo=UTC)
    event = create_event(
        staff,
        club,
        title="Summer Talk",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        timezone="Europe/London",
    )
    publish_event(staff, event)

    html = _html(client, f"/events/{event.pk}")

    assert (
        '<meta property="og:description" content="Tue 4 Jun, 19:00–21:00 (Europe/London) · '
        'Robotics Society">'
    ) in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    "build",
    [
        pytest.param("draft", id="draft"),
        pytest.param("pending-campus", id="pending-review-campus"),
        pytest.param("pending-members", id="pending-review-members"),
        pytest.param("cancelled", id="cancelled"),
        pytest.param("members-only", id="members-only"),
        pytest.param("unlisted-club", id="unlisted-club"),
        pytest.param("inactive-club", id="inactive-club"),
        pytest.param("archived-club", id="archived-club"),
        pytest.param("unknown", id="unknown-id"),
    ],
)
def test_other_event_pages_get_no_tags(
    client: Client, previews_on: Any, staff: User, build: str
) -> None:
    """Events that are not public are served unchanged, and so are unknown ids.

    A case that is not public is a draft, an event waiting for review, a cancelled event, a
    members-only event, or an event of an unlisted, inactive or archived club.
    """
    if build == "unknown":
        path = f"/events/{uuid.uuid4()}"
    else:
        path = f"/events/{_non_public_event(staff, build).pk}"

    previews_on.ENGAGE_LINK_PREVIEWS = False
    plain = _html(client, path)
    previews_on.ENGAGE_LINK_PREVIEWS = True
    html = _html(client, path)

    assert html == plain
    assert "og:" not in html
    assert preview_tags(path) == ""


@pytest.mark.django_db
def test_club_page_shows_name_tagline_and_logo(
    client: Client, previews_on: Any, staff: User
) -> None:
    """A listed club's preview names the club, shows its tagline and logo, and never its members."""
    club = _club(staff, tagline="Build rovers every week")
    club.logo = _upload(staff, club, MediaAsset.Kind.ORG_LOGO)
    club.save(update_fields=["logo"])

    html = _html(client, "/clubs/robotics")

    assert '<meta property="og:title" content="Robotics Society">' in html
    assert '<meta property="og:description" content="Build rovers every week">' in html
    assert f'<meta property="og:url" content="{BASE}/clubs/robotics">' in html
    assert f'<meta property="og:image" content="{BASE}{club.logo.url}">' in html


@pytest.mark.django_db
def test_club_without_a_tagline_gets_a_default_description(
    client: Client, previews_on: Any, staff: User
) -> None:
    """A club with no tagline is described as a club on the brand."""
    _club(staff)

    html = _html(client, "/clubs/robotics")

    assert '<meta property="og:description" content="A club on Engage">' in html
    assert "og:image" not in html
    assert '<meta name="twitter:card" content="summary">' in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    "build",
    [
        pytest.param("unlisted", id="unlisted"),
        pytest.param("inactive", id="inactive"),
        pytest.param("archived", id="archived"),
    ],
)
def test_club_pages_that_are_not_public_get_no_tags(
    client: Client, previews_on: Any, staff: User, build: str
) -> None:
    """A club that is unlisted, inactive or archived is served unchanged."""
    if build == "unlisted":
        _club(staff, slug="hidden", name="Hidden", visibility="unlisted")
    else:
        club = _club(staff, slug="hidden", name="Hidden")
        status = (
            Organization.Status.INACTIVE if build == "inactive" else Organization.Status.ARCHIVED
        )
        Organization.objects.filter(pk=club.pk).update(status=status)
        club.refresh_from_db()
        assert club.status == status

    previews_on.ENGAGE_LINK_PREVIEWS = False
    plain = _html(client, "/clubs/hidden")
    previews_on.ENGAGE_LINK_PREVIEWS = True
    html = _html(client, "/clubs/hidden")

    assert html == plain
    assert "og:" not in html
    assert preview_tags("/clubs/hidden") == ""


def _non_public_event(staff: User, build: str) -> Event:
    """Create an event in a state that must never get a preview.

    Only a draft is left unpublished. The club's status is changed after the event exists.

    Args:
        staff: The staff member who creates the club and the event.
        build: The case name from the parametrisation.

    Returns:
        The event.
    """
    if build == "unlisted-club":
        club = _club(staff, slug="secret-club", name="Secret Club", visibility="unlisted")
    else:
        club = _club(staff)
    members_only = build in ("members-only", "pending-members")
    audience = Event.Audience.MEMBER if members_only else None
    event = _event(staff, club, audience=audience, publish=build != "draft")
    if build == "cancelled":
        cancel_event(staff, event)
    if build.startswith("pending"):
        Event.objects.filter(pk=event.pk).update(status=Event.Status.PENDING_REVIEW)
        event.refresh_from_db()
        assert event.status == Event.Status.PENDING_REVIEW
    if build in ("inactive-club", "archived-club"):
        status = (
            Organization.Status.INACTIVE
            if build == "inactive-club"
            else Organization.Status.ARCHIVED
        )
        Organization.objects.filter(pk=club.pk).update(status=status)
        club.refresh_from_db()
        assert club.status == status
    return event


@pytest.mark.django_db
def test_context_paths_get_the_same_preview(client: Client, previews_on: Any, staff: User) -> None:
    """A course-context event or club page gets the same card, with the context in og:url."""
    club = _club(staff)
    event = _event(staff, club)

    event_html = _html(client, f"/c/ctx-1/events/{event.pk}")
    club_html = _html(client, "/c/ctx-1/clubs/robotics")

    assert f'<meta property="og:url" content="{BASE}/c/ctx-1/events/{event.pk}">' in event_html
    assert '<meta property="og:title" content="Robotics Night">' in event_html
    assert '<meta property="og:title" content="Robotics Society">' in club_html


@pytest.mark.django_db
def test_title_is_escaped(client: Client, previews_on: Any, staff: User) -> None:
    """A title with markup cannot break out of the meta tag or the title element."""
    club = _club(staff)
    event = _event(staff, club, title='"><script>alert(1)</script>')

    html = _html(client, f"/events/{event.pk}")

    assert "<script>alert(1)" not in html
    assert '<meta property="og:title" content="&quot;&gt;&lt;script&gt;alert(1)' in html


@pytest.mark.django_db
def test_without_a_public_base_url_there_is_no_url_or_picture(
    client: Client, previews_on: Any, staff: User
) -> None:
    """With no public base URL, the card keeps its title but has no og:url and no og:image."""
    previews_on.ENGAGE_PUBLIC_BASE_URL = ""
    club = _club(staff)
    club.logo = _upload(staff, club, MediaAsset.Kind.ORG_LOGO)
    club.save(update_fields=["logo"])
    event = _event(staff, club, cover=_upload(staff, club, MediaAsset.Kind.EVENT_COVER))

    html = _html(client, f"/events/{event.pk}")

    assert '<meta property="og:title" content="Robotics Night">' in html
    assert "og:url" not in html
    assert "og:image" not in html
    assert '<meta name="twitter:card" content="summary">' in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "base", "expected"),
    [
        ("/media/a.webp", BASE, f"{BASE}/media/a.webp"),
        ("https://cdn.example.edu/a.png", BASE, "https://cdn.example.edu/a.png"),
        ("javascript:alert(1)", BASE, ""),
        ("ftp://files.example.edu/a.png", BASE, ""),
        ("/media/a.webp", "", ""),
        ("", BASE, ""),
    ],
)
def test_picture_urls_must_be_absolute_http_or_relative_to_the_base(
    url: str, base: str, expected: str
) -> None:
    """Only a picture that a preview can fetch is named: an http(s) URL, or a path on the base."""
    assert _absolute_image(url, base) == expected


@pytest.mark.django_db
def test_preview_takes_at_most_two_queries(previews_on: Any, staff: User) -> None:
    """Measured on the function, not the whole page: theme resolution is not part of it."""
    club = _club(staff, tagline="Build rovers")
    club.logo = _upload(staff, club, MediaAsset.Kind.ORG_LOGO)
    club.save(update_fields=["logo"])
    public = _event(staff, club, cover=_upload(staff, club, MediaAsset.Kind.EVENT_COVER))
    members = _event(staff, club, audience=Event.Audience.MEMBER)
    draft = _event(staff, club, title="Draft", publish=False)

    paths = [
        f"/events/{public.pk}",
        f"/events/{members.pk}",
        f"/events/{draft.pk}",
        f"/events/{uuid.uuid4()}",
        "/clubs/robotics",
    ]
    for path in paths:
        with CaptureQueriesContext(connection) as context:
            preview_tags(path)
        assert len(context.captured_queries) <= 2, path
