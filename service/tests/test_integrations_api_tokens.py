"""Public API tokens: authentication, read-only scopes, public-only data and per-token budgets."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.api.throttling import ApiTokenThrottle
from engage.audit.models import AuditEvent
from engage.events.models import Event
from engage.events.services import (
    cancel_event,
    create_event,
    publish_event,
    revealed_checkin_pin,
    rotate_checkin_pin,
)
from engage.integrations.models import ApiScope, ApiToken
from engage.integrations.services import (
    API_TOKEN_LAST_USED_INTERVAL,
    find_api_token,
    issue_api_token,
    revoke_api_token,
)
from engage.organizations.models import Organization
from engage.organizations.services import create_organization

EVENTS = "/api/v1/events/"
ORGANIZATIONS = "/api/v1/organizations/"


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff user who creates clubs, events and tokens."""
    return User.objects.create_user(
        email="staff-api@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def club(staff: User) -> Organization:
    """Return a listed, active club."""
    return create_organization(staff, slug="public-club", name="Public Club")


def _event(staff: User, club: Organization, title: str, **extra: Any) -> Event:
    """Create an event starting tomorrow, as a draft.

    Args:
        staff: Actor creating the event.
        club: Hosting club.
        title: Event title.
        **extra: Extra keyword arguments for ``create_event``, such as an audience.

    Returns:
        The draft Event.
    """
    start = timezone.now() + timedelta(days=1)
    return create_event(
        staff,
        club,
        title=title,
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        **extra,
    )


def _client(raw_token: str) -> APIClient:
    """Return a client that presents a bearer token.

    Args:
        raw_token: The ``eng_`` value.

    Returns:
        An APIClient with the Authorization header set.
    """
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_token}")
    return client


def _titles(response: Any) -> set[str]:
    """Return the titles on one page of an events list response.

    Args:
        response: The DRF response of the list.

    Returns:
        The set of event titles.
    """
    return {row["title"] for row in response.json()["results"]}


@pytest.fixture
def read_all(staff: User) -> tuple[ApiToken, str]:
    """Issue a token that carries both read scopes.

    Args:
        staff: Staff user issuing the token.

    Returns:
        The stored token and its raw value.
    """
    return issue_api_token(
        staff,
        name="Reporting",
        scopes=[ApiScope.READ_EVENTS, ApiScope.READ_ORGANIZATIONS],
    )


@pytest.mark.django_db
def test_issued_token_is_stored_only_as_a_digest(staff: User) -> None:
    """The plaintext is returned once. The row keeps a SHA-256 digest and a short prefix."""
    token, raw = issue_api_token(staff, name="Dashboard", scopes=[ApiScope.READ_EVENTS])

    assert raw.startswith("eng_")
    assert token.token_hash == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert token.token_prefix == raw[:8]
    stored = [str(getattr(token, field.name)) for field in ApiToken._meta.fields]
    assert all(raw not in value for value in stored)
    assert str(token) == f"Dashboard ({raw[:8]})"
    assert find_api_token(raw) == token
    assert AuditEvent.objects.filter(action="api_token.created", object_id=str(token.pk)).exists()


@pytest.mark.django_db
def test_only_read_scopes_can_be_issued(staff: User) -> None:
    """A write scope and an attendance scope are not selectable, so they cannot be issued."""
    for scopes in (["write:events"], ["read:attendance"], []):
        with pytest.raises(ValidationError):
            issue_api_token(staff, name="Nope", scopes=scopes)
    with pytest.raises(ValidationError):
        issue_api_token(staff, name="   ", scopes=[ApiScope.READ_EVENTS])


@pytest.mark.django_db
def test_valid_token_lists_only_public_events_of_listed_active_clubs(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """Drafts, members-only, cancelled and unlisted or archived events never reach a token."""
    public_event = publish_event(staff, _event(staff, club, "Public talk"))
    _event(staff, club, "Draft only")
    publish_event(staff, _event(staff, club, "Members only", audience=Event.Audience.MEMBER))
    cancelled = publish_event(staff, _event(staff, club, "Cancelled talk"))
    cancel_event(staff, cancelled)
    unlisted = create_organization(
        staff,
        slug="unlisted-club",
        name="Unlisted",
        visibility=Organization.Visibility.UNLISTED,
    )
    publish_event(staff, _event(staff, unlisted, "Unlisted club event"))
    archived = create_organization(staff, slug="archived-club", name="Archived")
    publish_event(staff, _event(staff, archived, "Archived club event"))
    Organization.objects.filter(pk=archived.pk).update(status=Organization.Status.ARCHIVED)

    response = _client(read_all[1]).get(EVENTS)

    assert response.status_code == 200
    assert _titles(response) == {"Public talk"}
    # The check-in PIN is in the payload only as an empty field for a token, never its value.
    pin = revealed_checkin_pin(rotate_checkin_pin(staff, public_event))
    assert pin and pin not in response.content.decode()


@pytest.mark.django_db
def test_token_detail_hides_drafts_and_members_only_events(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """Retrieve gives 404 for anything the list would hide, and 200 for a public event."""
    public = publish_event(staff, _event(staff, club, "Open"))
    draft = _event(staff, club, "Draft")
    members = publish_event(staff, _event(staff, club, "Members", audience=Event.Audience.MEMBER))
    client = _client(read_all[1])

    assert client.get(f"{EVENTS}{public.pk}/").status_code == 200
    assert client.get(f"{EVENTS}{draft.pk}/").status_code == 404
    assert client.get(f"{EVENTS}{members.pk}/").status_code == 404


@pytest.mark.django_db
def test_token_sees_only_listed_active_organizations(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """The organization list and detail show listed, active clubs and nothing else."""
    unlisted = create_organization(
        staff,
        slug="hidden-club",
        name="Hidden",
        visibility=Organization.Visibility.UNLISTED,
    )
    client = _client(read_all[1])

    listing = client.get(ORGANIZATIONS)

    assert listing.status_code == 200
    assert {row["name"] for row in listing.json()["results"]} == {"Public Club"}
    assert client.get(f"{ORGANIZATIONS}{club.pk}/").status_code == 200
    assert client.get(f"{ORGANIZATIONS}{unlisted.pk}/").status_code == 404


@pytest.mark.django_db
def test_bad_tokens_fail_with_401_and_anonymous_requests_stay_403(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """Revoked, expired and unknown tokens get 401 with a bearer challenge."""
    token, raw = read_all
    publish_event(staff, _event(staff, club, "Public talk"))

    assert APIClient().get(EVENTS).status_code == 403
    assert APIClient().get(EVENTS, HTTP_AUTHORIZATION="Bearer abc").status_code == 403

    unknown = _client("eng_" + "x" * 43).get(EVENTS)
    assert unknown.status_code == 401
    assert unknown["WWW-Authenticate"] == "Bearer"

    too_long = _client("eng_" + "x" * 300).get(EVENTS)
    assert too_long.status_code == 401

    token.expires_at = timezone.now() - timedelta(seconds=1)
    token.save(update_fields=["expires_at"])
    assert _client(raw).get(EVENTS).status_code == 401

    token.expires_at = None
    token.save(update_fields=["expires_at"])
    assert _client(raw).get(EVENTS).status_code == 200

    revoke_api_token(staff, token)
    assert _client(raw).get(EVENTS).status_code == 401
    revoke_api_token(staff, token)  # a second revoke changes nothing
    assert AuditEvent.objects.filter(action="api_token.revoked").count() == 1


@pytest.mark.django_db
def test_token_scope_is_enforced_per_resource(staff: User, club: Organization) -> None:
    """A token with only one read scope cannot open the other resource."""
    _, events_only = issue_api_token(staff, name="Events", scopes=[ApiScope.READ_EVENTS])
    _, orgs_only = issue_api_token(staff, name="Orgs", scopes=[ApiScope.READ_ORGANIZATIONS])
    publish_event(staff, _event(staff, club, "Public talk"))

    assert _client(events_only).get(EVENTS).status_code == 200
    assert _client(events_only).get(ORGANIZATIONS).status_code == 403
    assert _client(events_only).get(f"{ORGANIZATIONS}{club.pk}/").status_code == 403
    assert _client(orgs_only).get(ORGANIZATIONS).status_code == 200
    assert _client(orgs_only).get(EVENTS).status_code == 403


@pytest.mark.django_db
def test_token_cannot_write_or_reach_other_actions(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """Writes, roster, attendance, pass and calendar routes refuse a token, scopes or not."""
    event = publish_event(staff, _event(staff, club, "Public talk"))
    client = _client(read_all[1])

    assert client.post(EVENTS, {"title": "x"}, format="json").status_code == 403
    assert client.patch(f"{EVENTS}{event.pk}/", {"title": "x"}, format="json").status_code == 403
    assert client.delete(f"{ORGANIZATIONS}{club.pk}/").status_code == 403
    assert client.post(f"{EVENTS}{event.pk}/rsvp/").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/registrations/").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/attendances/").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/pass/").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/checkin-display/").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/calendar.ics").status_code == 403
    assert client.get(f"{EVENTS}{event.pk}/attendance.csv").status_code == 403


@pytest.mark.django_db
def test_token_is_ignored_by_endpoints_outside_the_read_scopes(
    read_all: tuple[ApiToken, str],
) -> None:
    """Other endpoints treat a token request as anonymous, so they answer 403 as they would."""
    client = _client(read_all[1])

    assert client.get("/api/v1/memberships/").status_code == 403
    assert client.get("/api/v1/me/calendar-token/").status_code == 403
    assert client.get("/api/v1/me/notifications/").status_code == 403
    assert client.get("/api/v1/terms/").status_code == 403
    assert client.get("/api/v1/me/export/").status_code == 403


@pytest.mark.django_db
def test_last_used_at_is_stamped_at_most_once_a_minute(
    staff: User, club: Organization, read_all: tuple[ApiToken, str]
) -> None:
    """The first request stamps the token. Requests inside the minute do not write again."""
    token, raw = read_all
    publish_event(staff, _event(staff, club, "Public talk"))
    client = _client(raw)
    assert token.last_used_at is None

    client.get(EVENTS)
    first = ApiToken.objects.get(pk=token.pk).last_used_at
    assert first is not None

    client.get(EVENTS)
    assert ApiToken.objects.get(pk=token.pk).last_used_at == first

    ApiToken.objects.filter(pk=token.pk).update(
        last_used_at=timezone.now() - API_TOKEN_LAST_USED_INTERVAL - timedelta(seconds=1)
    )
    client.get(EVENTS)
    assert ApiToken.objects.get(pk=token.pk).last_used_at > first - API_TOKEN_LAST_USED_INTERVAL


@pytest.mark.django_db
def test_token_budget_is_per_token(
    monkeypatch: pytest.MonkeyPatch, staff: User, read_all: tuple[ApiToken, str]
) -> None:
    """One token that uses its budget is throttled, and another token keeps its own budget."""
    monkeypatch.setitem(ApiTokenThrottle.THROTTLE_RATES, "api_token", "2/minute")
    _, other_raw = issue_api_token(staff, name="Other", scopes=[ApiScope.READ_EVENTS])
    busy = _client(read_all[1])

    assert busy.get(EVENTS).status_code == 200
    assert busy.get(EVENTS).status_code == 200
    assert busy.get(EVENTS).status_code == 429
    assert _client(other_raw).get(EVENTS).status_code == 200


@pytest.mark.django_db
def test_token_lookup_ignores_expired_revoked_and_unknown_values(staff: User) -> None:
    """The service helper returns only a usable token."""
    token, raw = issue_api_token(staff, name="Helper", scopes=[ApiScope.READ_EVENTS])
    assert find_api_token(raw) == token
    assert find_api_token("eng_" + "y" * 43) is None
    assert find_api_token(raw, now=timezone.now() + timedelta(days=400)) == token
    token.expires_at = timezone.now() - timedelta(hours=1)
    token.save(update_fields=["expires_at"])
    assert find_api_token(raw) is None


PUBLIC_EVENT_FIELDS = {
    "id",
    "organization",
    "title",
    "description",
    "category",
    "starts_at",
    "ends_at",
    "timezone",
    "location",
    "url",
}
PUBLIC_ORGANIZATION_FIELDS = {
    "id",
    "name",
    "slug",
    "tagline",
    "description",
    "category",
    "logo_url",
    "cover_image_url",
}


@pytest.mark.django_db
def test_token_responses_carry_only_the_public_fields(
    staff: User, read_all: tuple[ApiToken, str]
) -> None:
    """A token sees a short public shape. Contacts, counts, RSVP details and PINs are left out."""
    private_club = create_organization(
        staff, slug="contact-club", name="Contact Club", contact_email="officer.private@example.edu"
    )
    event = publish_event(staff, _event(staff, private_club, "Open evening", capacity=40))
    client = _client(read_all[1])

    listing = client.get(EVENTS).json()["results"]
    detail = client.get(f"{EVENTS}{event.pk}/").json()
    organizations = client.get(ORGANIZATIONS).json()["results"]
    club_detail = client.get(f"{ORGANIZATIONS}{private_club.pk}/").json()

    assert {frozenset(row) for row in listing} == {frozenset(PUBLIC_EVENT_FIELDS)}
    assert set(detail) == PUBLIC_EVENT_FIELDS
    assert set(detail["organization"]) == {"id", "name", "slug"}
    assert {frozenset(row) for row in organizations} == {frozenset(PUBLIC_ORGANIZATION_FIELDS)}
    assert set(club_detail) == PUBLIC_ORGANIZATION_FIELDS
    body = client.get(f"{ORGANIZATIONS}{private_club.pk}/").content.decode()
    assert "officer.private@example.edu" not in body
    assert "capacity" not in detail


@pytest.mark.django_db
def test_session_requests_keep_the_full_fields(staff: User, read_all: tuple[ApiToken, str]) -> None:
    """The public shape is for tokens only. A signed-in staff member still gets the full records."""
    club = create_organization(
        staff, slug="full-club", name="Full Club", contact_email="officer.full@example.edu"
    )
    event = publish_event(staff, _event(staff, club, "Full record", capacity=40))
    session = APIClient()
    session.force_authenticate(user=staff)

    organization = session.get(f"{ORGANIZATIONS}{club.pk}/").json()
    event_detail = session.get(f"{EVENTS}{event.pk}/").json()

    assert organization["contact_email"] == "officer.full@example.edu"
    assert "member_count" in organization
    assert "capacity" in event_detail
    assert "questions" in event_detail


@pytest.mark.django_db
def test_token_lists_only_clubs_and_never_a_course_space(
    staff: User, read_all: tuple[ApiToken, str]
) -> None:
    """A listed, active course space is not a club, so a token reaches neither it nor its events."""
    club = create_organization(staff, slug="club-only", name="Club Only")
    space = create_organization(
        staff,
        slug="space-only",
        name="Course Space Only",
        kind=Organization.Kind.COURSE_SPACE,
    )
    publish_event(staff, _event(staff, club, "Club talk"))
    publish_event(staff, _event(staff, space, "Space session", audience=Event.Audience.CAMPUS))
    client = _client(read_all[1])

    organizations = client.get(ORGANIZATIONS).json()["results"]
    events = _titles(client.get(EVENTS))

    assert {row["name"] for row in organizations} == {"Club Only"}
    assert events == {"Club talk"}
    assert client.get(f"{ORGANIZATIONS}{space.pk}/").status_code == 404
