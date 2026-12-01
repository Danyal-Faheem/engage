"""Public campus and club calendar feeds: off by default, and only public events in them."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone
from icalendar import Calendar
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Event
from engage.events.services import (
    cancel_event,
    create_event,
    publish_event,
    rotate_calendar_feed_token,
)
from engage.organizations.models import Organization
from engage.organizations.services import create_organization

CAMPUS_PATH = "/api/v1/calendar/campus.ics"


@pytest.fixture
def staff_user(db: None) -> User:
    """Return a staff user who manages clubs and events."""
    return User.objects.create_user(
        email="staff-cal@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def learner(db: None) -> User:
    """Return an ordinary learner."""
    return User.objects.create_user(email="learner-cal@example.edu", display_name="Learner")


def _event(
    staff: User,
    organization: Organization,
    title: str,
    *,
    days: int = 1,
    audience: str | None = None,
) -> Event:
    """Create a draft event starting ``days`` from now.

    Args:
        staff: Actor creating the event.
        organization: Hosting organization.
        title: Event title, also used as the ICS SUMMARY.
        days: Days from now until the start.
        audience: Optional audience, for members-only events.

    Returns:
        The draft Event.
    """
    start = timezone.now() + timedelta(days=days)
    return create_event(
        staff,
        organization,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=audience,
    )


def _summaries(content: bytes) -> set[str]:
    """Parse an ICS body and return the SUMMARY of every VEVENT.

    Args:
        content: Raw .ics bytes.

    Returns:
        The set of event summaries.
    """
    calendar = Calendar.from_ical(content)
    return {str(component.get("SUMMARY")) for component in calendar.walk("VEVENT")}


@pytest.mark.django_db
def test_public_feeds_are_404_unless_switched_on(settings: Any, staff_user: User) -> None:
    """Both public feeds answer 404 while ENGAGE_PUBLIC_CALENDAR is off, even for a public club."""
    club = create_organization(staff_user, slug="open-club", name="Open Club")
    publish_event(staff_user, _event(staff_user, club, "Visible"))
    settings.ENGAGE_PUBLIC_CALENDAR = False

    anonymous = APIClient()
    assert anonymous.get(CAMPUS_PATH).status_code == 404
    assert anonymous.get("/api/v1/calendar/clubs/open-club.ics").status_code == 404


@pytest.mark.django_db
def test_campus_feed_lists_only_published_listed_campus_upcoming_events(
    settings: Any, staff_user: User
) -> None:
    """Drafts, cancelled, members-only, ended and unlisted events never appear in the feed."""
    settings.ENGAGE_PUBLIC_CALENDAR = True
    listed = create_organization(staff_user, slug="listed-club", name="Listed Club")
    unlisted = create_organization(
        staff_user,
        slug="unlisted-club",
        name="Unlisted Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    archived = create_organization(staff_user, slug="old-club", name="Old Club")

    publish_event(staff_user, _event(staff_user, listed, "Included"))
    _event(staff_user, listed, "Draft only")
    cancelled = publish_event(staff_user, _event(staff_user, listed, "Cancelled"))
    cancel_event(staff_user, cancelled)
    publish_event(
        staff_user,
        _event(staff_user, listed, "Members only", audience=Event.Audience.MEMBER),
    )
    ended = publish_event(staff_user, _event(staff_user, listed, "Already ended"))
    past_start = timezone.now() - timedelta(days=3)
    Event.objects.filter(pk=ended.pk).update(
        starts_at=past_start, ends_at=past_start + timedelta(hours=2)
    )
    publish_event(staff_user, _event(staff_user, unlisted, "Unlisted club event"))
    publish_event(staff_user, _event(staff_user, archived, "Archived club event"))
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)

    response = APIClient().get(CAMPUS_PATH)

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/calendar")
    assert response["Cache-Control"] == "public, max-age=300"
    assert _summaries(response.content) == {"Included"}
    assert b"BEGIN:VCALENDAR" in response.content


@pytest.mark.django_db
def test_club_feed_by_slug_or_id_lists_that_clubs_public_events(
    settings: Any, staff_user: User
) -> None:
    """A club's feed holds its public events, addressed by slug or by id."""
    settings.ENGAGE_PUBLIC_CALENDAR = True
    club = create_organization(staff_user, slug="robotics", name="Robotics")
    other = create_organization(staff_user, slug="chess", name="Chess")
    publish_event(staff_user, _event(staff_user, club, "Robot night"))
    publish_event(staff_user, _event(staff_user, other, "Chess night"))
    publish_event(
        staff_user, _event(staff_user, club, "Members robot", audience=Event.Audience.MEMBER)
    )

    by_slug = APIClient().get("/api/v1/calendar/clubs/robotics.ics")
    by_id = APIClient().get(f"/api/v1/calendar/clubs/{club.pk}.ics")

    assert by_slug.status_code == 200
    assert _summaries(by_slug.content) == {"Robot night"}
    assert _summaries(by_id.content) == {"Robot night"}
    assert by_slug["Cache-Control"] == "public, max-age=300"


@pytest.mark.django_db
def test_club_feed_is_404_for_unlisted_archived_course_space_or_unknown(
    settings: Any, staff_user: User
) -> None:
    """A club the public cannot see gets 404, so the feed does not reveal that it exists."""
    settings.ENGAGE_PUBLIC_CALENDAR = True
    unlisted = create_organization(
        staff_user,
        slug="hidden",
        name="Hidden",
        visibility=Organization.Visibility.UNLISTED,
    )
    archived = create_organization(staff_user, slug="closed", name="Closed")
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)
    space = create_organization(staff_user, slug="course-space", name="Space")
    Organization.objects.filter(pk=space.pk).update(kind=Organization.Kind.COURSE_SPACE)

    anonymous = APIClient()
    for ref in (unlisted.slug, archived.slug, space.slug, "no-such-club", "not-a-uuid-or-slug"):
        assert anonymous.get(f"/api/v1/calendar/clubs/{ref}.ics").status_code == 404
    assert anonymous.get(f"/api/v1/calendar/clubs/{unlisted.pk}.ics").status_code == 404


@pytest.mark.django_db
def test_public_feed_ignores_a_personal_token_and_needs_no_sign_in(
    settings: Any, staff_user: User, learner: User
) -> None:
    """The public feed serves anonymous requests and does not treat a token as a credential."""
    settings.ENGAGE_PUBLIC_CALENDAR = True
    club = create_organization(staff_user, slug="public", name="Public")
    publish_event(staff_user, _event(staff_user, club, "Open to all"))
    rotate_calendar_feed_token(learner)

    response = APIClient().get(f"{CAMPUS_PATH}?token=bogus")

    assert response.status_code == 200
    assert _summaries(response.content) == {"Open to all"}


@pytest.mark.django_db
def test_public_feed_budget_is_per_client_ip_not_per_token(settings: Any) -> None:
    """Varying ``?token=`` does not give a public feed a fresh budget; the IP does."""
    settings.ENGAGE_PUBLIC_CALENDAR = True
    settings.ENGAGE_THROTTLE_CALENDAR_FEED = "2/min"
    cache.clear()

    anonymous = APIClient()
    assert anonymous.get(f"{CAMPUS_PATH}?token=first").status_code == 200
    assert anonymous.get(f"{CAMPUS_PATH}?token=second").status_code == 200
    throttled = anonymous.get(f"{CAMPUS_PATH}?token=third")
    assert throttled.status_code == 429
    assert int(throttled["Retry-After"]) >= 1
