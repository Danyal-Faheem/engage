"""Involvement record sharing: one-time tokens, the link limit, the public view and throttle."""

from __future__ import annotations

import hashlib
import io
from datetime import timedelta
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.services import (
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.organizations.models import Membership, Organization, RecordShare
from engage.organizations.services import (
    MAX_ACTIVE_RECORD_SHARES,
    create_organization,
    create_record_share,
    request_membership,
)

SHARES_PATH = "/api/v1/me/record/shares/"
MY_RECORD_PATH = "/api/v1/me/record/"


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student who shares a record."""
    return User.objects.create_user(email="share-learner@example.edu", display_name="Ada Lovelace")


@pytest.fixture
def signed_in(learner: User) -> APIClient:
    """Return an API client signed in as the learner."""
    client = APIClient()
    client.force_authenticate(user=learner)
    return client


@pytest.fixture
def anonymous() -> APIClient:
    """Return an API client with no session."""
    return APIClient()


def _create(client: APIClient, days: int = 30) -> dict[str, Any]:
    """Create a record link and return the response body.

    Args:
        client: The client that creates the link.
        days: The link's length in days.

    Returns:
        The response body, which carries the path with the token.
    """
    response = client.post(SHARES_PATH, {"expires_in_days": days}, format="json")
    assert response.status_code == 201, response.content
    body: dict[str, Any] = response.json()
    return body


def _token(body: dict[str, Any]) -> str:
    """Return the raw token from a create response.

    Args:
        body: The create response body.

    Returns:
        The token, which is the part of ``path`` after ``/record/``.
    """
    return str(body["path"]).removeprefix("/record/")


def _public_path(token: str) -> str:
    """Return the public API path for a token.

    Args:
        token: The raw token.

    Returns:
        The path, ``/api/v1/record/<token>/``.
    """
    return f"/api/v1/record/{token}/"


@pytest.mark.django_db
def test_token_is_shown_once_and_only_its_hash_is_stored(
    signed_in: APIClient, learner: User
) -> None:
    """The create call returns the token, the row holds only its SHA-256, and the list omits it."""
    body = _create(signed_in)
    token = _token(body)

    share = RecordShare.objects.get(pk=body["id"])
    assert share.token_hash == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token not in share.token_hash
    assert share.user_id == learner.pk

    listing = signed_in.get(SHARES_PATH)
    assert listing.status_code == 200
    assert listing["Cache-Control"] == "private, no-cache, no-store, must-revalidate"
    assert token not in listing.content.decode()
    assert "path" not in listing.json()[0]
    assert listing.json()[0]["id"] == body["id"]


@pytest.mark.django_db
def test_create_response_is_not_cached(signed_in: APIClient) -> None:
    """The response that carries a token is marked no-store."""
    response = signed_in.post(SHARES_PATH, {"expires_in_days": 90}, format="json")

    assert response.status_code == 201
    assert response["Cache-Control"] == "no-store"


@pytest.mark.django_db
@pytest.mark.parametrize("days", [7, 0, 31, None])
def test_only_the_offered_lengths_are_accepted(signed_in: APIClient, days: Any) -> None:
    """Only 30, 90 and 365 days are offered, so any other length is refused."""
    response = signed_in.post(SHARES_PATH, {"expires_in_days": days}, format="json")

    assert response.status_code == 400
    assert RecordShare.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("days", [30, 90, 365])
def test_each_offered_length_sets_the_expiry(signed_in: APIClient, days: int) -> None:
    """The link expires that many days from now."""
    before = timezone.now()
    body = _create(signed_in, days=days)

    share = RecordShare.objects.get(pk=body["id"])
    assert share.expires_at >= before + timedelta(days=days)
    assert share.expires_at <= timezone.now() + timedelta(days=days)


@pytest.mark.django_db
def test_a_student_has_at_most_five_live_links(signed_in: APIClient) -> None:
    """The sixth live link is refused, and the message says how to make room."""
    for _ in range(MAX_ACTIVE_RECORD_SHARES):
        _create(signed_in)

    response = signed_in.post(SHARES_PATH, {"expires_in_days": 30}, format="json")

    assert response.status_code == 400
    assert "5 active links" in response.content.decode()
    assert RecordShare.objects.count() == MAX_ACTIVE_RECORD_SHARES


@pytest.mark.django_db
def test_revoked_and_expired_links_do_not_count_toward_the_limit(
    signed_in: APIClient, learner: User
) -> None:
    """Turning a link off, or letting it expire, makes room for another."""
    bodies = [_create(signed_in) for _ in range(MAX_ACTIVE_RECORD_SHARES)]

    assert signed_in.post(f"{SHARES_PATH}{bodies[0]['id']}/revoke/").status_code == 204
    _create(signed_in)  # back to five live links

    RecordShare.objects.filter(pk=bodies[1]["id"]).update(
        expires_at=timezone.now() - timedelta(days=1)
    )
    _create(signed_in)  # the expired link frees a slot again

    refused = signed_in.post(SHARES_PATH, {"expires_in_days": 30}, format="json")
    assert refused.status_code == 400


@pytest.mark.django_db
def test_revoke_turns_the_link_off_and_twice_is_harmless(signed_in: APIClient) -> None:
    """Revoking removes the link from the list. A second revoke still succeeds."""
    body = _create(signed_in)

    assert signed_in.post(f"{SHARES_PATH}{body['id']}/revoke/").status_code == 204
    assert signed_in.post(f"{SHARES_PATH}{body['id']}/revoke/").status_code == 204
    assert signed_in.get(SHARES_PATH).json() == []


@pytest.mark.django_db
def test_a_student_cannot_revoke_another_students_link(
    signed_in: APIClient, anonymous: APIClient
) -> None:
    """Revoking someone else's link, or an unknown id, returns 404 and changes nothing."""
    other = User.objects.create_user(email="share-other@example.edu", display_name="Other")
    other_client = APIClient()
    other_client.force_authenticate(user=other)
    body = _create(other_client)
    token = _token(body)

    assert signed_in.post(f"{SHARES_PATH}{body['id']}/revoke/").status_code == 404
    unknown = "00000000-0000-0000-0000-000000000000"
    assert signed_in.post(f"{SHARES_PATH}{unknown}/revoke/").status_code == 404

    assert anonymous.get(_public_path(token)).status_code == 200


@pytest.mark.django_db
def test_public_view_opens_only_while_the_link_is_live(
    signed_in: APIClient, anonymous: APIClient
) -> None:
    """Active gives the record. Expired, revoked and unknown links all get the same 404."""
    active = _create(signed_in)
    active_token = _token(active)

    response = anonymous.get(_public_path(active_token))
    assert response.status_code == 200
    body = response.json()
    assert body["display_name"] == "Ada Lovelace"
    assert body["expires_on"] == active["expires_on"]
    assert "campus_name" in body
    assert body["terms"] == []
    assert "@" not in response.content.decode()

    expired = _create(signed_in)
    RecordShare.objects.filter(pk=expired["id"]).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    revoked = _create(signed_in)
    signed_in.post(f"{SHARES_PATH}{revoked['id']}/revoke/")

    not_found = anonymous.get(_public_path("not-a-real-token"))
    expired_response = anonymous.get(_public_path(_token(expired)))
    revoked_response = anonymous.get(_public_path(_token(revoked)))

    for refused in (not_found, expired_response, revoked_response):
        assert refused.status_code == 404
        assert refused.json() == {"detail": "Not found."}
        assert refused.content == not_found.content


@pytest.mark.django_db
def test_purge_removes_record_links_thirty_days_after_they_end(learner: User) -> None:
    """A revoked or expired link is purged once it has been off for 30 days. Others are kept."""
    now = timezone.now()

    def share(label: str, *, expires_at: Any, revoked_at: Any = None) -> RecordShare:
        return RecordShare.objects.create(
            user=learner,
            token_hash=hashlib.sha256(label.encode()).hexdigest(),
            expires_at=expires_at,
            revoked_at=revoked_at,
        )

    # The revoked link expires in a year, so only its revocation can make it purgeable.
    old_revoked = share(
        "old-revoked", expires_at=now + timedelta(days=365), revoked_at=now - timedelta(days=31)
    )
    old_expired = share("old-expired", expires_at=now - timedelta(days=31))
    recent_revoked = share(
        "recent-revoked", expires_at=now + timedelta(days=30), revoked_at=now - timedelta(days=29)
    )
    recent_expired = share("recent-expired", expires_at=now - timedelta(days=29))
    live = share("live", expires_at=now + timedelta(days=30))

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)

    assert not RecordShare.objects.filter(pk__in=[old_revoked.pk, old_expired.pk]).exists()
    assert set(RecordShare.objects.values_list("pk", flat=True)) == {
        recent_revoked.pk,
        recent_expired.pk,
        live.pk,
    }
    assert "RecordShare: 2 row(s) purged." in out.getvalue()


@pytest.mark.django_db
def test_public_record_names_clubs_and_events_but_not_their_slugs(
    signed_in: APIClient, anonymous: APIClient, learner: User
) -> None:
    """A shared record names each club and event, but never gives a club's address (its slug)."""
    staff = User.objects.create_user(
        email="share-staff@example.edu", display_name="Staff", is_staff=True
    )
    club = create_organization(
        staff,
        slug="secret-club-slug",
        name="Robotics Club",
        membership_policy=Organization.MembershipPolicy.OPEN,
    )
    assert request_membership(club, learner).state == Membership.State.ACTIVE
    soon = timezone.now() + timedelta(days=3)
    event = create_event(
        staff, club, title="Build night", starts_at=soon, ends_at=soon + timedelta(hours=1)
    )
    publish_event(staff, event)
    check_in_registration(staff, register_for_event(event, learner), checked_in_at=soon)

    response = anonymous.get(_public_path(_token(_create(signed_in))))

    assert response.status_code == 200
    body = response.json()
    clubs = [club_row for term in body["terms"] for club_row in term["clubs"]]
    events = [event_row for term in body["terms"] for event_row in term["events"]]
    assert [row["organization_name"] for row in clubs] == ["Robotics Club"]
    assert [row["club_name"] for row in events] == ["Robotics Club"]
    assert "organization_slug" not in clubs[0]
    assert "club_slug" not in events[0]
    assert "secret-club-slug" not in response.content.decode()


@pytest.mark.django_db
def test_public_view_sends_no_store_and_noindex_on_every_answer(
    signed_in: APIClient, anonymous: APIClient
) -> None:
    """Both the record and the 404 are uncacheable and kept out of search engines."""
    token = _token(_create(signed_in))

    for response in (anonymous.get(_public_path(token)), anonymous.get(_public_path("nope"))):
        assert response["Cache-Control"] == "no-store"
        assert "noindex" in response["X-Robots-Tag"]


@pytest.mark.django_db
def test_closed_accounts_links_are_not_served(
    signed_in: APIClient, anonymous: APIClient, learner: User
) -> None:
    """A deactivated or erased student's link stops working, even before its share is deleted."""
    token = _token(_create(signed_in))
    learner.is_active = False
    learner.save(update_fields=["is_active"])
    assert anonymous.get(_public_path(token)).status_code == 404

    learner.is_active = True
    learner.deleted_at = timezone.now()
    learner.save(update_fields=["is_active", "deleted_at"])
    assert anonymous.get(_public_path(token)).status_code == 404


@pytest.mark.django_db
def test_bad_links_share_one_budget_per_address(signed_in: APIClient, settings: Any) -> None:
    """Made-up, expired and revoked tokens from one address are counted together.

    IPv6 addresses in one /64 count as one address. Another address has its own budget.
    """
    settings.ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS = "3/min"
    expired, revoked = _create(signed_in), _create(signed_in)
    RecordShare.objects.filter(pk=expired["id"]).update(expires_at=timezone.now())
    signed_in.post(f"{SHARES_PATH}{revoked['id']}/revoke/")
    visitor = APIClient(REMOTE_ADDR="2001:db8:0:1::a")
    for token in ("made-up", _token(expired), _token(revoked)):
        assert visitor.get(_public_path(token)).status_code == 404

    neighbour = APIClient(REMOTE_ADDR="2001:db8:0:1::b")
    refused = neighbour.get(_public_path("another-made-up"))

    assert refused.status_code == 429
    assert 1 <= int(refused["Retry-After"]) <= 60
    elsewhere = APIClient(REMOTE_ADDR="2001:db8:0:2::a")
    assert elsewhere.get(_public_path("made-up")).status_code == 404


@pytest.mark.django_db
def test_bad_links_never_stop_working_ones_from_the_same_address(
    signed_in: APIClient, anonymous: APIClient, settings: Any
) -> None:
    """A campus behind one address can open shared records while someone there sends bad links.

    Working links use nothing from the address budget, and bad calendar links have their own.
    """
    settings.ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS = "1/min"
    working = _public_path(_token(_create(signed_in)))
    assert anonymous.get("/api/v1/me/calendar.ics?token=made-up").status_code == 401
    for _ in range(3):
        assert anonymous.get(working).status_code == 200
    assert anonymous.get(_public_path("made-up")).status_code == 404
    assert anonymous.get(_public_path("made-up")).status_code == 429

    assert anonymous.get(working).status_code == 200


@pytest.mark.django_db
def test_each_working_link_has_its_own_budget(
    signed_in: APIClient, anonymous: APIClient, settings: Any
) -> None:
    """One busy link does not stop another, and a query string does not give it a new budget."""
    settings.ENGAGE_THROTTLE_CALENDAR_FEED = "2/min"
    busy, quiet = (_public_path(_token(_create(signed_in))) for _ in range(2))
    assert anonymous.get(busy).status_code == 200
    assert anonymous.get(busy).status_code == 200

    refused = anonymous.get(f"{busy}?token=another")

    assert refused.status_code == 429
    assert int(refused["Retry-After"]) >= 1
    assert APIClient(REMOTE_ADDR="198.51.100.7").get(busy).status_code == 429
    assert anonymous.get(quiet).status_code == 200


@pytest.mark.django_db
def test_my_record_needs_a_signed_in_student(anonymous: APIClient) -> None:
    """The student's own record is not available to an anonymous client."""
    response = anonymous.get(MY_RECORD_PATH)

    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_my_record_is_private_and_not_cached(signed_in: APIClient, learner: User) -> None:
    """The own record is private, returned under the student's own name, and never cached."""
    response = signed_in.get(MY_RECORD_PATH)

    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-cache, no-store, must-revalidate"
    assert response.json()["display_name"] == learner.display_name
    assert "@" not in response.content.decode()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="requires PostgreSQL row-lock semantics",
)
def test_postgres_concurrent_creates_cannot_exceed_the_limit(race: Any, learner: User) -> None:
    """Two creates at once, with four live links, let exactly one through."""
    for _ in range(MAX_ACTIVE_RECORD_SHARES - 1):
        RecordShare.objects.create(
            user=learner,
            token_hash=hashlib.sha256(f"seed-{_}".encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=30),
        )

    outcomes = race(
        lambda: create_record_share(learner, expires_in_days=30),
        lambda: create_record_share(learner, expires_in_days=30),
    )

    successes = [outcome for outcome in outcomes if outcome is None]
    refusals = [outcome for outcome in outcomes if outcome is not None]
    assert len(successes) == 1
    assert len(refusals) == 1
    assert "5 active links" in str(refusals[0])
    live = RecordShare.objects.filter(user=learner, revoked_at__isnull=True).count()
    assert live == MAX_ACTIVE_RECORD_SHARES
