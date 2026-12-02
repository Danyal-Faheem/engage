"""Open Graph tags for public event and club pages, so a pasted link shows its title and picture.

The tags exist only when ``ENGAGE_LINK_PREVIEWS`` is on. A public event or club shows its title,
date, club and picture, and a club shows its tagline. Every other page (members-only events,
drafts, events waiting for review, cancelled events, unlisted, inactive or archived clubs, unknown
ids) gets no tags, so it is served unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urljoin, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.utils.html import escape

from engage.branding import DEFAULT_NAME
from engage.events.models import Event
from engage.events.services import visible_events_for
from engage.organizations.models import Organization

EVENT_PATH = re.compile(
    r"^/(?:c/[^/]+/)?events/"
    r"(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$"
)
CLUB_PATH = re.compile(r"^/(?:c/[^/]+/)?clubs/(?P<slug>[-a-z0-9_]+)/?$")

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class _Card:
    """What a link preview says about one page.

    Attributes:
        title: The page title, shown on its own in the preview.
        description: One line under the title.
        image: A stored or external picture URL, or an empty string when there is none.
    """

    title: str
    description: str
    image: str


def preview_tags(path: str) -> str:
    """Return the Open Graph tags for a request path, or nothing for that path.

    Args:
        path: The request path, such as ``/events/<uuid>`` or ``/c/<context>/clubs/<slug>``.

    Returns:
        HTML tags for the head, one per line. An empty string when the setting is off or the page
        has no preview.
    """
    if not getattr(settings, "ENGAGE_LINK_PREVIEWS", False):
        return ""
    event_match = EVENT_PATH.match(path)
    card: _Card | None
    if event_match is not None:
        card = _event_card(UUID(event_match["id"]))
    else:
        club_match = CLUB_PATH.match(path)
        card = _club_card(club_match["slug"]) if club_match is not None else None
    if card is None:
        return ""
    return _tags(card, path)


def _event_card(event_id: UUID) -> _Card | None:
    """Build the card for an event page, or None when the event is not public.

    The public rule is ``visible_events_for`` for an anonymous visitor, narrowed to club events.
    Anything that rule hides, members-only events included, gets no card. The request runs one
    query.

    Args:
        event_id: The event's primary key.

    Returns:
        The card, or None when the page gets no tags.
    """
    event = (
        visible_events_for(AnonymousUser())
        .filter(pk=event_id, organization__kind=Organization.Kind.CLUB)
        .select_related("cover", "organization__cover", "organization__logo")
        .first()
    )
    if event is None:
        return None
    club = event.organization
    image = (
        (event.cover.url if event.cover is not None else "")
        or club.resolved_cover_image_url
        or club.resolved_logo_url
    )
    return _Card(event.title, f"{_when(event)} · {club.name}", image)


def _club_card(slug: str) -> _Card | None:
    """Build the card for a club page, or None when the club is not listed and active.

    Args:
        slug: The club's slug.

    Returns:
        The card, or None when the page gets no tags.
    """
    club = (
        Organization.objects.select_related("cover", "logo")
        .filter(
            slug=slug,
            kind=Organization.Kind.CLUB,
            status=Organization.Status.ACTIVE,
            visibility=Organization.Visibility.LISTED,
        )
        .first()
    )
    if club is None:
        return None
    description = club.tagline or f"A club on {_brand_name()}"
    return _Card(club.name, description, club.resolved_cover_image_url or club.resolved_logo_url)


def _when(event: Event) -> str:
    """Describe an event's start and end in its own time zone, in plain English.

    Args:
        event: The event, with its start, end and time zone.

    Returns:
        Text such as ``Thu 4 Dec, 18:00–20:00 (Europe/London)``.
    """
    try:
        zone = ZoneInfo(event.timezone)
        zone_name = event.timezone
    except (KeyError, ValueError):
        zone = ZoneInfo("UTC")
        zone_name = "UTC"
    starts = event.starts_at.astimezone(zone)
    ends = event.ends_at.astimezone(zone)
    if starts.date() == ends.date():
        span = f"{_day(starts)}, {starts:%H:%M}–{ends:%H:%M}"
    else:
        span = f"{_day(starts)}, {starts:%H:%M} to {_day(ends)}, {ends:%H:%M}"
    return f"{span} ({zone_name})"


def _day(moment: datetime) -> str:
    """Return a day as ``Thu 4 Dec``, without relying on the process locale.

    Args:
        moment: Any datetime in the day to name.

    Returns:
        The weekday, day of the month and month in English.
    """
    return f"{_WEEKDAYS[moment.weekday()]} {moment.day} {_MONTHS[moment.month - 1]}"


def _brand_name() -> str:
    """Return the brand name the site shows.

    This reads the setting directly. ``resolve_theme`` also looks up the connector kind, which is
    a database query that these tags do not need.

    Returns:
        ``ENGAGE_BRAND_NAME``, or the default name when it is empty.
    """
    return str(getattr(settings, "ENGAGE_BRAND_NAME", "") or DEFAULT_NAME)


def _public_base_url() -> str:
    """Return the public origin without a trailing slash, or an empty string when unset.

    Returns:
        ``ENGAGE_PUBLIC_BASE_URL`` with no trailing slash.
    """
    return str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")


def _absolute_image(url: str, base: str) -> str:
    """Return a picture URL that a link preview can fetch, or an empty string.

    Relative media paths take the public base. Absolute URLs are kept only when they are http or
    https. Without a base there is no picture, so the card has none.

    Args:
        url: The stored or external picture URL, possibly relative.
        base: The public origin, or an empty string.

    Returns:
        The absolute URL, or an empty string.
    """
    if not url or not base:
        return ""
    absolute = urljoin(f"{base}/", url)
    return absolute if urlsplit(absolute).scheme in ("http", "https") else ""


def _tags(card: _Card, path: str) -> str:
    """Render the Open Graph tags for one card. Every value is HTML-escaped.

    The page's own ``<title>`` is left as it is: the SPA never resets ``document.title``, and the
    service worker caches navigations as the shell.

    Args:
        card: The card to render.
        path: The request path, used for ``og:url``.

    Returns:
        The tags, one per line.
    """
    brand = _brand_name()
    base = _public_base_url()
    image = _absolute_image(card.image, base)
    lines = [
        f'<meta property="og:site_name" content="{escape(brand)}">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:title" content="{escape(card.title)}">',
        f'<meta property="og:description" content="{escape(card.description)}">',
    ]
    if base:
        lines.append(f'<meta property="og:url" content="{escape(base + quote(path))}">')
    if image:
        lines.append(f'<meta property="og:image" content="{escape(image)}">')
    card_type = "summary_large_image" if image else "summary"
    lines.append(f'<meta name="twitter:card" content="{card_type}">')
    return "\n".join(lines)
